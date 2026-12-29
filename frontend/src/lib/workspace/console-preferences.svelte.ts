import type { InstancePath } from './api';
import type { Action } from './console';

type HistoryItem = { key: string; value: string; favourite: boolean };
export const scrollback = [500, 1000, 2000] as const;
type Limit = (typeof scrollback)[number] | null;
type Preferences = {
  pins: string[] | null;
  history: HistoryItem[];
  recording: Record<string, boolean>;
  limit: Limit;
};
const defaults: Preferences = { pins: null, history: [], recording: {}, limit: null };
const historyLimit = 100;
const favouriteLimit = 25;

function matches(item: HistoryItem, key: string, value: string) {
  return item.key === key && item.value === value;
}

function parse(raw: string | null): Preferences {
  if (raw === null) return defaults;
  const data: Partial<Preferences> = JSON.parse(raw);
  if (
    !data ||
    !(
      data.pins === null ||
      (Array.isArray(data.pins) && data.pins.every((key) => typeof key === 'string'))
    ) ||
    !Array.isArray(data.history) ||
    data.history.length > historyLimit ||
    !data.history.every(
      (item) =>
        item &&
        typeof item.key === 'string' &&
        typeof item.value === 'string' &&
        typeof item.favourite === 'boolean',
    ) ||
    data.history.filter((item) => item.favourite).length > favouriteLimit ||
    !data.recording ||
    typeof data.recording !== 'object' ||
    Array.isArray(data.recording) ||
    !Object.values(data.recording).every((flag) => typeof flag === 'boolean') ||
    !(data.limit === null || scrollback.some((n) => n === data.limit))
  )
    throw new Error('Invalid console preferences.');
  return data as Preferences;
}

export function consoleStorageKey(user: string, path: InstancePath) {
  return 'yukibot.console.v1.' + JSON.stringify([user, path.node_name, path.app_name]);
}

/** A window and its popout share the same scoped settings. Drafts and output stay in memory. */
export class ConsolePreferences {
  readonly key: string;
  private stored: string | null = null;
  data = $state.raw<Preferences>(defaults);
  warning = $state('');

  constructor(user: string, path: InstancePath) {
    this.key = consoleStorageKey(user, path);
    this.reload();
  }

  reload() {
    try {
      const raw = localStorage.getItem(this.key);
      if (raw === this.stored && !this.warning) return;
      this.data = parse(raw);
      this.stored = raw;
      this.warning = '';
    } catch {
      this.warning = 'Could not load saved console preferences. Changes will stay in this tab.';
    }
  }

  private update(change: (current: Preferences) => Partial<Preferences> | undefined) {
    // A popout can write before this window receives its storage event.
    if (!this.warning) this.reload();
    const changes = change(this.data);
    if (!changes) return;
    this.data = { ...this.data, ...changes };
    if (this.warning) return;
    try {
      const raw = JSON.stringify(this.data);
      localStorage.setItem(this.key, raw);
      this.stored = raw;
    } catch {
      this.warning = 'Could not save console preferences. Changes will stay in this tab.';
    }
  }

  setLimit(limit: Limit) {
    this.update(() => ({ limit }));
  }

  isPinned(action: Action) {
    return this.data.pins?.includes(action.key) ?? action.hints.pinned;
  }

  togglePin(action: Action, actions: readonly Action[]) {
    this.update((data) => {
      const pins = data.pins ?? actions.filter((item) => item.hints.pinned).map((item) => item.key);
      return {
        pins: pins.includes(action.key)
          ? pins.filter((key) => key !== action.key)
          : [...pins, action.key],
      };
    });
  }

  resetPins() {
    this.update(() => ({ pins: null }));
  }

  records({ key, hints }: Action): boolean {
    const { recording } = this.data;
    return Object.hasOwn(recording, key) ? recording[key]! : hints.save_history;
  }

  setRecording(action: Action, enabled: boolean) {
    this.update(({ recording }) => ({ recording: { ...recording, [action.key]: enabled } }));
  }

  remember(action: Action, value: string) {
    if (!value) return;
    this.update(({ history }) => {
      if (!this.records(action)) return;
      const match = history.find((item) => matches(item, action.key, value));
      const next = [
        match ?? { key: action.key, value, favourite: false },
        ...history.filter((item) => item !== match),
      ];
      if (next.length > historyLimit) {
        let oldest = next.length - 1;
        while (next[oldest]?.favourite) oldest--;
        next.splice(oldest, 1);
      }
      return { history: next };
    });
  }

  private hasRoom = $derived(
    this.data.history.filter((entry) => entry.favourite).length < favouriteLimit,
  );

  canFavourite(item: HistoryItem) {
    return item.favourite || this.hasRoom;
  }

  toggleFavourite(item: HistoryItem) {
    this.update(({ history }) => {
      if (!this.canFavourite(item)) return;
      return {
        history: history.map((entry) =>
          matches(entry, item.key, item.value) ? { ...entry, favourite: !item.favourite } : entry,
        ),
      };
    });
  }

  remove(item: HistoryItem) {
    this.update(({ history }) => ({
      history: history.filter((entry) => !matches(entry, item.key, item.value)),
    }));
  }

  clearHistory() {
    this.update(() => ({ history: [] }));
  }
}
