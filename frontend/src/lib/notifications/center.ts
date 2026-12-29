import { randomId } from '../id';
import { startCountdown, type ActiveCountdown, type Countdown } from './countdown';
import {
  catalog,
  commonInput,
  notificationTone,
  parseEvent,
  parseHistory,
  parseIdentifier,
  parseMessageText,
  parseNotification,
  parsePresentation,
  parseSettings,
  type DeepReadonly,
  type DeliveryPolicy,
  type HistoryEntry,
  type MessageInput,
  type MessagePatch,
  type Notification,
  type NotificationAction,
  type NotificationPatch,
  type NotificationScope,
  type OperationInput,
  type OperationPatch,
  type OperationNotification,
  type Presentation,
  type Settings,
} from './contracts';

export interface NotificationClock {
  now(): number;
  epochMs(): number;
  schedule(callback: () => void, delayMs: number): ReturnType<typeof setTimeout>;
  cancel(timer: ReturnType<typeof setTimeout>): void;
}
export interface NotificationStorage {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
}
export interface ResolvedPresentation extends DeliveryPolicy {
  density: Settings['density'];
  variant: NonNullable<Presentation['variant']>;
  color: NonNullable<Presentation['color']>;
}
export interface NotificationView extends DeepReadonly<HistoryEntry> {
  presentation: Readonly<ResolvedPresentation>;
  countdown?: ActiveCountdown;
  update_sequence: number;
  remaining_ms: number;
  paused: boolean;
  busy_actions: readonly string[];
  available_actions: readonly string[];
  action_error: string | null;
}
export interface NotificationSnapshot {
  active: readonly NotificationView[];
  visible: readonly NotificationView[];
  history: readonly NotificationView[];
  has_archived: boolean;
  queued: number;
  history_open: boolean;
  storage_error: string | null;
  settings: Readonly<Settings>;
  announcement: { sequence: number; role: 'status' | 'alert'; text: string } | null;
}
export interface NotificationHandle<Patch extends NotificationPatch = NotificationPatch> {
  readonly id: string;
  update(patch: Patch): void;
  dismiss(): void;
}
export interface OperationHandle extends NotificationHandle<OperationPatch> {
  finish(phase: Exclude<OperationNotification['phase'], 'running'>, message: string): void;
}
export interface ProgressUpdate {
  id: string;
  progress: NonNullable<OperationNotification['progress']>;
}
export type ActionHandler = (notification: NotificationView) => void | Promise<void>;
interface RecordState {
  entry: HistoryEntry;
  countdown?: ActiveCountdown;
  updateSequence: number;
  presentation: ResolvedPresentation;
  remainingMs: number;
  pauses: Set<'pointer' | 'focus'>;
  busy: Map<string, NotificationAction>;
  actionError: string | null;
  announcedContent: string | null;
}
export interface CenterOptions {
  ownerId: string | null;
  settings?: Partial<Settings>;
  storage?: NotificationStorage;
  storageKey?: string;
  clock?: NotificationClock;
  onStorageError?: (error: Error) => void;
}
const defaultClock: NotificationClock = {
  now: () => performance.now(),
  epochMs: () => Date.now(),
  schedule: (callback, delayMs) => setTimeout(callback, delayMs),
  cancel: (timer) => clearTimeout(timer),
};
const priorities = { high: 0, normal: 1, low: 2 } as const;
const settingKeys = Object.keys(catalog.settings) as (keyof Settings)[];
const HISTORY_WRITE_DELAY_MS = 100;
const HISTORY_PAUSE_REASON = 'history-open';
// Browser timers accept signed 32-bit millisecond delays.
const MAX_TIMER_MS = 2_147_483_647;

function sameScope(left: NotificationScope, right: NotificationScope): boolean {
  if (left.kind === 'global') return right.kind === 'global';
  if (left.kind === 'page') return right.kind === 'page' && left.path === right.path;
  return right.kind === 'dialog' && left.id === right.id;
}

function sameContext(left: Notification['context'], right: Notification['context']): boolean {
  return (
    left.node === right.node && left.app === right.app && left.operation_id === right.operation_id
  );
}

/** Owns delivery, operations, actions, and tab history independently of Svelte rendering. */
export class NotificationCenter {
  readonly ownerId: string | null;
  private settings: Settings;
  private readonly records = new Map<string, RecordState>();
  private readonly actions = new Map<string, ActionHandler>();
  private readonly presets = new Map(Object.entries(catalog.presets));
  private readonly subscribers = new Set<(snapshot: NotificationSnapshot) => void>();
  private readonly globalPauses = new Set<string>();
  private readonly processedEvents = new Set<string>();
  private readonly clock: NotificationClock;
  private readonly storage?: NotificationStorage;
  private readonly storageKey: string;
  private readonly reportStorageError: (error: Error) => void;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private storageTimer: ReturnType<typeof setTimeout> | null = null;
  private historyDirty = false;
  private notifying = false;
  private notificationPending = false;
  private attached = false;
  private lastTick: number;
  private visibleIds: string[] = [];
  private historyOpen = false;
  private storageError: string | null = null;
  private announcement: NotificationSnapshot['announcement'] = null;
  private announcementSequence = 0;
  private updateSequence = 0;
  private snapshot!: NotificationSnapshot;

  constructor(options: CenterOptions) {
    this.ownerId = options.ownerId === null ? null : parseIdentifier(options.ownerId);
    this.settings = parseSettings({ ...catalog.settings, ...options.settings });
    this.clock = options.clock ?? defaultClock;
    this.lastTick = this.clock.now();
    this.storage = options.storage;
    this.storageKey =
      options.storageKey ??
      `yukibot-notifications:v1:${this.ownerId === null ? 'anonymous' : `account:${this.ownerId}`}`;
    this.reportStorageError = options.onStorageError ?? ((error) => console.error(error));
    this.restore();
    this.publish('unchanged');
  }

  subscribe = (subscriber: (snapshot: NotificationSnapshot) => void): (() => void) => {
    const subscription = (snapshot: NotificationSnapshot): void => subscriber(snapshot);
    this.subscribers.add(subscription);
    try {
      subscriber(this.snapshot);
    } catch (error) {
      this.subscribers.delete(subscription);
      throw error;
    }
    return () => this.subscribers.delete(subscription);
  };

  /** Delivery timeouts count visible time. Server countdowns run independently. */
  attach(): () => void {
    if (this.attached) throw new Error('This notification center already has a renderer.');
    this.attached = true;
    this.lastTick = this.clock.now();
    this.publish('unchanged');
    let attached = true;
    return () => {
      if (!attached) return;
      attached = false;
      this.advance();
      this.attached = false;
      this.historyOpen = false;
      this.globalPauses.delete(HISTORY_PAUSE_REASON);
      this.publish('unchanged');
      this.flushHistory();
    };
  }

  configure(settings: Partial<Settings>): void {
    const validated = parseSettings({ ...this.settings, ...settings });
    if (settingKeys.every((key) => validated[key] === this.settings[key])) return;
    this.advance();
    this.settings = validated;
    for (const record of this.records.values())
      record.presentation = {
        ...record.presentation,
        density:
          record.entry.notification.presentation.density ??
          this.presets.get(record.entry.notification.preset ?? 'default')?.density ??
          this.settings.density,
      };
    this.publish();
  }

  registerPreset(id: string, input: Partial<Presentation>, replace = false): void {
    parseIdentifier(id);
    if (this.presets.has(id) && !replace)
      throw new Error(`Notification preset already registered: ${id}`);
    this.presets.set(id, parsePresentation({ ...catalog.common.presentation, ...input }));
  }

  registerAction(id: string, handler: ActionHandler): () => void {
    parseIdentifier(id);
    if (this.actions.has(id)) throw new Error(`Notification action already registered: ${id}`);
    this.actions.set(id, handler);
    this.publish('unchanged');
    let registered = true;
    return () => {
      if (!registered) return;
      registered = false;
      this.actions.delete(id);
      this.publish('unchanged');
    };
  }

  canInvoke(actionId: string): boolean {
    return this.actions.has(actionId);
  }

  hasNotification(id: string): boolean {
    return this.records.has(id);
  }

  isActive(id: string): boolean {
    return this.records.get(id)?.entry.status === 'active';
  }

  notify(
    input: Omit<MessageInput, 'message'> & { message: string | Countdown },
  ): NotificationHandle<MessagePatch> {
    const countdown =
      typeof input.message === 'string' ? undefined : startCountdown(input.message, this.clock);
    const common = commonInput(input);
    if (countdown) {
      if (common.presentation.timeout_ms)
        throw new Error('A countdown already defines the notification lifetime.');
      common.presentation.timeout_ms = 0;
    }
    const notification = parseNotification(
      structuredClone({
        ...common,
        kind: 'message',
        message: countdown?.message ?? input.message,
        tone: input.tone ?? 'info',
      }),
    );
    return this.handle(this.put(notification, input.id, { countdown }));
  }

  operation(input: OperationInput, { resumeRestored = false } = {}): OperationHandle {
    const notification = parseNotification(
      structuredClone({
        ...commonInput(input),
        kind: 'operation',
        message: input.message,
        phase: input.phase ?? 'running',
        progress: input.progress === undefined ? { kind: 'indeterminate' } : input.progress,
      }),
    );
    const handle = this.handle(this.put(notification, input.id, { resumeRestored }));
    return {
      ...handle,
      finish: (phase, message) => this.update(handle.id, { phase, message, progress: null }),
    };
  }

  /** Keep live counters in memory until the next history write or page exit. */
  updateProgress(id: string, progress: ProgressUpdate['progress']): void {
    this.updateProgressBatch([{ id, progress }]);
  }

  /** Validate the complete sample before publishing a single snapshot to all renderers. */
  updateProgressBatch(updates: readonly ProgressUpdate[]): void {
    if (!updates.length) return;
    const validated = updates.map(({ id, progress }) => {
      const record = this.requireRecord(id);
      const data = record.entry.notification;
      if (data.kind !== 'operation' || data.phase !== 'running')
        throw new Error('Only running operations can report progress.');
      return { record, notification: parseNotification({ ...data, progress: { ...progress } }) };
    });
    const now = this.clock.epochMs();
    for (const { record, notification } of validated) {
      record.entry.notification = notification;
      record.entry.updated_at_ms = Math.max(record.entry.updated_at_ms, now);
      record.updateSequence = ++this.updateSequence;
    }
    this.publish('defer');
  }

  async track<T>(
    promise: Promise<T>,
    messages: { running: string; succeeded: string; failed: string },
  ): Promise<T> {
    // Observe the task before validation so even invalid presentation input cannot leave an unhandled rejection.
    const outcome = promise.then(
      (result) => ({ phase: 'succeeded' as const, result }),
      (error: unknown) => ({ phase: 'failed' as const, error }),
    );
    const running = parseMessageText(messages.running);
    const succeeded = parseMessageText(messages.succeeded);
    const failed = parseMessageText(messages.failed);
    const operation = this.operation({ message: running });
    const settled = await outcome;
    // Clearing or evicting history must not change the result of the underlying task.
    if (this.records.has(operation.id))
      operation.finish(settled.phase, settled.phase === 'succeeded' ? succeeded : failed);
    if (settled.phase === 'failed') throw settled.error;
    return settled.result;
  }

  update(id: string, patch: NotificationPatch): void {
    const record = this.requireRecord(id);
    const old = record.entry.notification;
    if (patch.id !== undefined && patch.id !== id)
      throw new Error('A notification ID cannot change.');
    if (old.kind === 'message' && (patch.phase !== undefined || patch.progress !== undefined))
      throw new Error('Message notifications cannot have operation progress.');
    if (old.kind === 'operation' && patch.tone !== undefined)
      throw new Error('Operation tone is determined by its phase.');
    const common = commonInput({
      ...old,
      ...patch,
      context: { ...old.context, ...patch.context },
      presentation: { ...old.presentation, ...patch.presentation },
    });
    const next =
      old.kind === 'message'
        ? {
            ...common,
            kind: old.kind,
            tone: patch.tone ?? old.tone,
            message: patch.message ?? old.message,
          }
        : {
            ...common,
            kind: old.kind,
            phase: patch.phase ?? old.phase,
            progress: patch.progress === undefined ? old.progress : patch.progress,
            message: patch.message ?? old.message,
          };
    const countdown =
      patch.message === undefined && patch.presentation?.timeout_ms === undefined
        ? record.countdown
        : undefined;
    this.put(parseNotification(structuredClone(next)), id, { countdown });
  }

  dismiss(id: string): void {
    this.end(id, 'dismissed');
  }
  /** Keep the last known state until its source can confirm whether to resume delivery. */
  suspend(id: string): void {
    this.end(id, 'restored');
  }
  dismissAll(): void {
    for (const record of this.records.values())
      if (record.entry.status === 'active') this.end(record.entry.id, 'dismissed', false);
    this.publish();
  }
  clearScope(scope: NotificationScope): void {
    for (const record of this.records.values()) {
      if (sameScope(record.entry.notification.scope, scope))
        this.end(record.entry.id, 'scope_closed', false);
    }
    this.publish();
  }
  openHistory(): void {
    if (this.historyOpen) return;
    this.historyOpen = true;
    this.pauseAll(HISTORY_PAUSE_REASON, true);
  }
  closeHistory(): void {
    if (!this.historyOpen) return;
    this.historyOpen = false;
    this.pauseAll(HISTORY_PAUSE_REASON, false);
  }
  clearHistory(): void {
    for (const [id, record] of this.records)
      if (record.entry.status !== 'active') this.records.delete(id);
    this.publish();
  }

  pause(id: string, reason: 'pointer' | 'focus', paused: boolean): void {
    const record = this.records.get(id);
    if (!record || record.pauses.has(reason) === paused) return;
    this.advance();
    if (paused) record.pauses.add(reason);
    else record.pauses.delete(reason);
    this.publish('unchanged');
  }
  pauseAll(reason: string, paused: boolean): void {
    if (this.globalPauses.has(reason) === paused) return;
    this.advance();
    if (paused) this.globalPauses.add(reason);
    else this.globalPauses.delete(reason);
    this.publish('unchanged');
  }

  async invoke(id: string, actionId: string): Promise<void> {
    const record = this.requireRecord(id);
    const action = record.entry.notification.actions.find((action) => action.id === actionId);
    const handler = this.actions.get(actionId);
    if (!action || action.kind !== 'command' || !handler)
      throw new Error(`Notification command is unavailable: ${actionId}`);
    if (record.busy.has(actionId)) return;
    this.advance();
    record.busy.set(actionId, action);
    record.actionError = null;
    this.publish('unchanged');
    try {
      await handler(this.view(record));
      if (action.dismiss_on_success && this.records.get(id)?.busy.get(actionId) === action)
        this.dismiss(id);
    } catch (error) {
      const current = this.records.get(id);
      if (current?.busy.get(actionId) === action)
        current.actionError =
          error instanceof Error ? error.message : 'The notification action failed.';
      throw error;
    } finally {
      if (record.busy.get(actionId) === action) {
        this.advance();
        record.busy.delete(actionId);
        this.publish('unchanged');
      }
    }
  }

  /** Transport-independent receiver. Authentication/routing and live streams belong to their adapters. */
  acceptEvent(value: unknown): boolean {
    const event = parseEvent(structuredClone(value));
    if (this.ownerId === null || event.owner_id !== this.ownerId)
      throw new Error('Notification event belongs to a different owner.');
    const existing = this.records.get(event.id);
    if (
      this.processedEvents.has(event.event_id) ||
      (existing && event.revision <= existing.entry.backend_revision)
    )
      return false;
    if (event.kind === 'dismiss' && !existing)
      throw new Error(`Cannot dismiss unknown backend notification: ${event.id}`);
    this.processedEvents.add(event.event_id);
    try {
      if (event.kind === 'upsert') {
        this.put(event.notification, event.id, {
          backend: { revision: event.revision, resurface: event.resurface },
        });
      } else if (existing) {
        existing.entry.backend_revision = event.revision;
        existing.entry.source = 'backend';
        existing.updateSequence = ++this.updateSequence;
        existing.entry.updated_at_ms = Math.max(existing.entry.updated_at_ms, this.clock.epochMs());
        this.end(event.id, 'dismissed', false);
        this.publish();
      }
    } catch (error) {
      this.processedEvents.delete(event.event_id);
      throw error;
    }
    while (this.processedEvents.size > this.settings.history_limit + this.settings.max_queued) {
      const oldest = this.processedEvents.values().next().value;
      if (oldest !== undefined) this.processedEvents.delete(oldest);
    }
    return true;
  }

  private handle(id: string): NotificationHandle {
    return { id, update: (patch) => this.update(id, patch), dismiss: () => this.dismiss(id) };
  }
  private requireRecord(id: string): RecordState {
    const record = this.records.get(id);
    if (!record) throw new Error(`Unknown notification: ${id}`);
    return record;
  }
  private resolve(notification: Notification, restored = false): ResolvedPresentation {
    const tone = notificationTone(notification);
    const policy = catalog.policies[tone];
    const preset =
      this.presets.get(notification.preset ?? 'default') ??
      (restored ? catalog.presets.default : undefined);
    if (!policy || !preset)
      throw new Error(`Unknown notification preset or policy: ${notification.preset ?? tone}`);
    const presentation = notification.presentation;
    const timeoutMs = presentation.timeout_ms ?? preset.timeout_ms ?? policy.timeout_ms;
    const timed = timeoutMs > 0;
    const interactive = notification.actions.length > 0 || notification.details !== null;
    const result: ResolvedPresentation = {
      timeout_ms: timeoutMs,
      dismissible: !timed && (presentation.dismissible ?? preset.dismissible ?? true),
      priority: presentation.priority ?? preset.priority ?? policy.priority,
      density: presentation.density ?? preset.density ?? this.settings.density,
      role: policy.role,
      variant:
        presentation.variant ??
        preset.variant ??
        (!timed ||
        interactive ||
        (notification.kind === 'operation' && notification.phase === 'running')
          ? 'console'
          : 'status'),
      color: presentation.color ?? preset.color ?? 'semantic',
    };
    // Earlier clients stored timed diagnostics as Status before expandable content selected Console.
    if (
      restored &&
      result.variant === 'status' &&
      timed &&
      notification.actions.length === 0 &&
      notification.details !== null
    )
      result.variant = 'console';
    if (result.variant === 'status' && (!timed || interactive))
      throw new Error(
        'Status notifications must expire and cannot contain actions or expandable details.',
      );
    if (!timed && !result.dismissible && !notification.actions.length)
      throw new Error('Persistent notifications require a dismiss button or an action.');
    const ids = new Set<string>();
    for (const action of notification.actions) {
      if (ids.has(action.id)) throw new Error(`Duplicate notification action: ${action.id}`);
      ids.add(action.id);
    }
    return result;
  }
  private put(
    notification: Notification,
    requestedId?: string,
    {
      backend,
      resumeRestored,
      countdown,
    }: {
      backend?: { revision: number; resurface: boolean };
      resumeRestored?: boolean;
      countdown?: ActiveCountdown;
    } = {},
  ): string {
    let id = requestedId === undefined ? undefined : parseIdentifier(requestedId);
    const previous = id === undefined ? undefined : this.records.get(id);
    const resurface =
      backend?.resurface || (resumeRestored && previous?.entry.status === 'restored');
    const presentation = this.resolve(
      notification,
      !resurface &&
        previous !== undefined &&
        previous.entry.status !== 'active' &&
        previous.entry.notification.preset === notification.preset,
    );
    this.advance();
    let grouped = false;
    if (id === undefined && notification.group_key !== null) {
      const record = [...this.records.values()].find(
        ({ entry }) =>
          entry.status === 'active' &&
          entry.source === 'local' &&
          entry.notification.kind === notification.kind &&
          entry.notification.group_key === notification.group_key &&
          sameContext(entry.notification.context, notification.context) &&
          sameScope(entry.notification.scope, notification.scope),
      );
      if (record) {
        id = record.entry.id;
        grouped = true;
      }
    }
    id ??= randomId();
    const old = this.records.get(id);
    if (old && old.entry.notification.kind !== notification.kind)
      throw new Error('A notification cannot change kind.');
    const now = Math.max(this.clock.epochMs(), old?.entry.updated_at_ms ?? 0);
    const entry: HistoryEntry = {
      id,
      notification,
      created_at_ms: old?.entry.created_at_ms ?? now,
      updated_at_ms: now,
      occurrences: (old?.entry.occurrences ?? 1) + (grouped ? 1 : 0),
      backend_revision: backend?.revision ?? old?.entry.backend_revision ?? 0,
      source: backend ? 'backend' : (old?.entry.source ?? 'local'),
      status: resurface ? 'active' : (old?.entry.status ?? 'active'),
    };
    const busy = old?.busy ?? new Map<string, NotificationAction>();
    // An operation can move beyond a command (e.g. Cancel) before its request settles.
    if (notification.kind === 'operation' && busy.size) {
      for (const command of busy.keys()) {
        if (
          !notification.actions.some((action) => action.kind === 'command' && action.id === command)
        )
          busy.delete(command);
      }
    }
    const record: RecordState = {
      entry,
      countdown: entry.status === 'active' ? countdown : undefined,
      updateSequence: ++this.updateSequence,
      presentation,
      remainingMs: presentation.timeout_ms,
      pauses: old?.pauses ?? new Set(),
      busy,
      actionError: null,
      announcedContent:
        entry.status === 'active' && old?.entry.status !== 'active'
          ? null
          : (old?.announcedContent ?? null),
    };
    this.records.set(id, record);
    this.publish();
    return id;
  }
  private end(id: string, status: Exclude<HistoryEntry['status'], 'active'>, publish = true): void {
    const record = this.records.get(id);
    if (!record || record.entry.status !== 'active') return;
    this.advance();
    this.archive(record, status);
    if (publish) this.publish();
  }
  private archive(record: RecordState, status: Exclude<HistoryEntry['status'], 'active'>): void {
    record.entry.status = status;
    record.countdown = undefined;
    record.updateSequence = ++this.updateSequence;
    record.entry.updated_at_ms = Math.max(record.entry.updated_at_ms, this.clock.epochMs());
    record.pauses.clear();
    this.historyDirty = true;
  }
  private advance(): void {
    const now = this.clock.now();
    const elapsed = Math.max(0, now - this.lastTick);
    this.lastTick = now;
    if (!this.attached || this.globalPauses.size) return;
    for (const id of this.visibleIds) {
      const record = this.records.get(id);
      if (
        !record ||
        record.entry.status !== 'active' ||
        record.pauses.size ||
        record.busy.size ||
        record.presentation.timeout_ms === 0
      )
        continue;
      record.remainingMs = Math.max(0, record.remainingMs - elapsed);
      if (record.remainingMs === 0) this.archive(record, 'expired');
    }
  }
  private view(record: RecordState): NotificationView {
    const { countdown } = record;
    return {
      ...record.entry,
      countdown,
      presentation: record.presentation,
      update_sequence: record.updateSequence,
      remaining_ms: record.remainingMs,
      paused:
        !countdown &&
        (!this.attached ||
          this.globalPauses.size > 0 ||
          record.pauses.size > 0 ||
          record.busy.size > 0),
      busy_actions: [...record.busy.keys()],
      available_actions: record.entry.notification.actions
        .filter((action) => action.kind === 'command' && this.actions.has(action.id))
        .map((action) => action.id),
      action_error: record.actionError,
    };
  }
  private publish(persist: 'write' | 'defer' | 'unchanged' = 'write'): void {
    this.advance();
    if (this.timer !== null) {
      this.clock.cancel(this.timer);
      this.timer = null;
    }
    const active: RecordState[] = [];
    for (const record of this.records.values()) {
      if (record.entry.status !== 'active') continue;
      if (record.countdown) {
        record.remainingMs = record.countdown.remainingMs;
        if (!record.remainingMs) {
          this.archive(record, 'expired');
          continue;
        }
      }
      active.push(record);
    }
    active.sort(
      (a, b) =>
        priorities[a.presentation.priority] - priorities[b.presentation.priority] ||
        a.entry.created_at_ms - b.entry.created_at_ms,
    );
    for (const record of active.splice(this.settings.max_visible + this.settings.max_queued))
      this.archive(record, 'overflow');
    const displayed = active.slice(0, this.settings.max_visible);
    this.visibleIds = displayed.map(({ entry }) => entry.id);
    for (const record of this.records.values()) {
      if (!this.attached || this.historyOpen || !this.visibleIds.includes(record.entry.id)) {
        record.pauses.delete('pointer');
        record.pauses.delete('focus');
      }
    }
    const cutoff = this.clock.epochMs() - this.settings.history_ttl_ms;
    const newest = [...this.records.values()].sort(
      (a, b) =>
        b.entry.updated_at_ms - a.entry.updated_at_ms || b.updateSequence - a.updateSequence,
    );
    let archived = 0;
    const retained = newest.filter((record) => {
      if (record.entry.status === 'active') return true;
      if (archived++ < this.settings.history_limit && record.entry.updated_at_ms >= cutoff)
        return true;
      this.records.delete(record.entry.id);
      this.historyDirty = true;
      return false;
    });
    const announcements: { text: string; role: ResolvedPresentation['role'] }[] = [];
    for (const record of this.attached && this.globalPauses.size === 0 ? displayed : []) {
      const data = record.entry.notification;
      const content = JSON.stringify([
        data.context.node,
        data.context.app,
        data.title,
        data.message,
        notificationTone(data),
        data.kind === 'operation' ? data.phase : null,
      ]);
      if (record.announcedContent === content) continue;
      record.announcedContent = content;
      announcements.push({
        role: record.presentation.role,
        text: [
          data.context.node,
          data.context.app,
          data.title,
          record.countdown?.message ?? data.message,
        ]
          .filter(Boolean)
          .join(': '),
      });
    }
    if (announcements.length)
      this.announcement = {
        sequence: ++this.announcementSequence,
        role: announcements.some((item) => item.role === 'alert') ? 'alert' : 'status',
        text: announcements.map((item) => item.text).join('. '),
      };
    let nextExpiry = Infinity;
    const activeViewsById = new Map<string, NotificationView>();
    const activeViews = active.map((record, index) => {
      const view = this.view(record);
      if (
        record.countdown ||
        (index < this.settings.max_visible && !view.paused && view.presentation.timeout_ms > 0)
      )
        nextExpiry = Math.min(nextExpiry, view.remaining_ms);
      activeViewsById.set(view.id, view);
      return view;
    });
    const visible = activeViews.slice(0, this.settings.max_visible);
    const history = retained
      .slice(0, this.settings.history_limit)
      .map((record) => activeViewsById.get(record.entry.id) ?? this.view(record));
    this.snapshot = {
      active: activeViews,
      visible,
      history,
      has_archived: retained.some(({ entry }) => entry.status !== 'active'),
      queued: Math.max(0, active.length - visible.length),
      settings: this.settings,
      history_open: this.historyOpen,
      storage_error: this.storageError,
      announcement: this.announcement,
    };
    if (Number.isFinite(nextExpiry))
      this.timer = this.clock.schedule(
        () => {
          this.timer = null;
          this.publish('unchanged');
        },
        Math.min(MAX_TIMER_MS, Math.ceil(nextExpiry)),
      );
    this.historyDirty ||= persist !== 'unchanged';
    if (this.storage && this.historyDirty && this.storageTimer === null && persist !== 'defer')
      this.storageTimer = this.clock.schedule(() => this.flushHistory(), HISTORY_WRITE_DELAY_MS);
    this.emitSnapshot();
  }
  private emitSnapshot(): void {
    this.notificationPending = true;
    if (this.notifying) return;
    this.notifying = true;
    try {
      while (this.notificationPending) {
        this.notificationPending = false;
        const snapshot = this.snapshot;
        for (const subscriber of [...this.subscribers])
          if (this.subscribers.has(subscriber)) subscriber(snapshot);
      }
    } finally {
      this.notifying = false;
    }
  }
  /** Flush pending history before a page leaves; normal updates coalesce into one bounded write. */
  flushHistory(): void {
    if (this.storageTimer !== null) {
      this.clock.cancel(this.storageTimer);
      this.storageTimer = null;
    }
    if (!this.historyDirty || !this.storage) return;
    this.historyDirty = false;
    const previousError = this.storageError;
    this.persist(this.snapshot.history);
    if (previousError !== this.storageError) this.publish('unchanged');
  }
  private storageFailed(error: unknown): void {
    const failure =
      error instanceof Error ? error : new Error('Notification history storage failed.');
    if (this.storageError !== failure.message) {
      this.storageError = failure.message;
      this.reportStorageError(failure);
    }
  }
  private restore(): void {
    if (!this.storage) return;
    try {
      const raw = this.storage.getItem(this.storageKey);
      if (raw === null) return;
      const history = parseHistory(JSON.parse(raw));
      if (history.owner_id !== this.ownerId)
        throw new Error('Notification history belongs to a different owner.');
      this.updateSequence = history.entries.length;
      for (const [index, entry] of history.entries.entries()) {
        if (entry.updated_at_ms < this.clock.epochMs() - this.settings.history_ttl_ms) continue;
        if (this.records.has(entry.id))
          throw new Error(`Duplicate notification in history: ${entry.id}`);
        const presentation = this.resolve(entry.notification, true);
        this.records.set(entry.id, {
          entry: { ...entry, status: entry.status === 'active' ? 'restored' : entry.status },
          updateSequence: history.entries.length - index,
          presentation,
          remainingMs: 0,
          pauses: new Set(),
          busy: new Map(),
          actionError: null,
          announcedContent: null,
        });
      }
    } catch (error) {
      this.records.clear();
      this.storageFailed(error);
    }
  }
  private persist(history: readonly NotificationView[]): void {
    if (!this.storage) return;
    try {
      // Resolve developer presets before storage so archived entries survive code/config changes.
      const entries = history.map(
        ({
          presentation,
          countdown: _countdown,
          update_sequence: _sequence,
          remaining_ms: _remaining,
          paused: _paused,
          busy_actions: _busy,
          available_actions: _available,
          action_error: _error,
          ...entry
        }) => ({
          ...entry,
          notification: {
            ...entry.notification,
            presentation: {
              timeout_ms: presentation.timeout_ms,
              dismissible: presentation.dismissible,
              priority: presentation.priority,
              density: presentation.density,
              variant: presentation.variant,
              color: presentation.color,
            },
          },
        }),
      );
      this.storage.setItem(
        this.storageKey,
        JSON.stringify({ version: 1, owner_id: this.ownerId, entries }),
      );
      this.storageError = null;
    } catch (error) {
      this.storageFailed(error);
    }
  }
}
