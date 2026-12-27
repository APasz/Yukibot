import type { ValidateFunction } from 'ajv';
import type { components } from '../../generated/api';
import catalogData from '../../generated/notification-catalog.json';
import textLimitData from '../../generated/notification-text-limits.json';
import {
  validatePayload,
  validateEvent,
  validateHistory,
  validateSettings,
  validateCatalog,
  validatePresentation,
  validateIdentifier,
  validateMessageText,
} from '../../generated/notification-validators.js';

type Schemas = components['schemas'];
export type Notification = Schemas['NotificationPayload'];
export type MessageNotification = Schemas['MessageNotification'];
export type OperationNotification = Schemas['OperationNotification'];
export type NotificationEvent = Schemas['NotificationEvent'];
export type NotificationScope = Schemas['NotificationScope'];
export type NotificationAction = Schemas['NotificationAction'];
export type NotificationHistory = Schemas['NotificationHistory'];
export type HistoryEntry = Schemas['NotificationHistoryEntry'];
export type Presentation = Schemas['NotificationPresentation'];
export type Settings = Schemas['NotificationCenterSettings'];
export type Catalog = Schemas['NotificationCatalog'];
export type DeliveryPolicy = Schemas['NotificationDeliveryPolicy'];
export type Tone = MessageNotification['tone'] | 'ongoing';
export type DeepReadonly<T> = T extends object
  ? { readonly [K in keyof T]: DeepReadonly<T[K]> }
  : T;

function parse<T>(validator: ValidateFunction<T>, value: unknown, label: string): T {
  if (!validator(value))
    throw new Error(
      `Invalid ${label}: ${validator.errors?.map((error) => `${error.instancePath || '/'} ${error.message}`).join('; ')}`,
    );
  return value;
}

function freeze<T>(value: T): DeepReadonly<T> {
  if (value !== null && typeof value === 'object') {
    for (const child of Object.values(value)) freeze(child);
    Object.freeze(value);
  }
  return value as DeepReadonly<T>;
}

export const catalog = freeze(parse(validateCatalog, catalogData, 'notification catalog'));
export const textLimits = freeze(textLimitData);
const legacyPresentationDefaults: Readonly<Pick<Presentation, 'variant' | 'color'>> = {
  variant: catalog.common.presentation.variant,
  color: catalog.common.presentation.color,
};

/** Explicitly bound external feedback while leaving notification validation strict. */
export function truncateMessage(message: string, field: 'message' | 'details' = 'message'): string {
  return truncate(message, textLimits[field]);
}

const previewLength = 180;

export function messagePreview(message: string): string {
  return truncate(message.replace(/\s+/gu, ' ').trim(), previewLength);
}

/** Count Unicode code points only up to the limit. Reserve the last one for the ellipsis. */
function truncate(message: string, limit: number): string {
  if (message.length <= limit) return message;
  let offset = 0;
  let count = 0;
  for (const character of message) {
    if (++count === limit)
      return offset + character.length === message.length
        ? message
        : message.slice(0, offset).trimEnd() + '…';
    offset += character.length;
  }
  return message;
}

export const parseNotification = (value: unknown): Notification =>
  parse(validatePayload, value, 'notification');
export const parseEvent = (value: unknown): NotificationEvent =>
  parse(validateEvent, value, 'notification event');
function isObject(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

/** Supply the two presentation defaults absent from history written before toast variants. */
export function parseHistory(value: unknown): NotificationHistory {
  if (validateHistory(value)) return value;
  const needsUpgrade =
    validateHistory.errors?.some((error) => {
      const missingProperty: unknown = error.params.missingProperty;
      return (
        error.keyword === 'required' &&
        error.instancePath.endsWith('/presentation') &&
        typeof missingProperty === 'string' &&
        Object.hasOwn(legacyPresentationDefaults, missingProperty)
      );
    }) ?? false;
  if (needsUpgrade && isObject(value) && value.version === 1 && Array.isArray(value.entries)) {
    value = {
      ...value,
      entries: value.entries.map((entry: unknown) => {
        if (!isObject(entry) || !isObject(entry.notification)) return entry;
        const presentation = entry.notification.presentation;
        if (!isObject(presentation)) return entry;
        if (Object.hasOwn(presentation, 'variant') && Object.hasOwn(presentation, 'color'))
          return entry;
        return {
          ...entry,
          notification: {
            ...entry.notification,
            presentation: {
              ...legacyPresentationDefaults,
              ...presentation,
            },
          },
        };
      }),
    };
  }
  return parse(validateHistory, value, 'notification history');
}
export const parseSettings = (value: unknown): Settings =>
  parse(validateSettings, value, 'notification settings');
export const parsePresentation = (value: unknown): Presentation =>
  parse(validatePresentation, value, 'notification presentation');
export const parseIdentifier = (value: unknown): string =>
  parse(validateIdentifier, value, 'notification identifier');
export const parseMessageText = (value: unknown): string =>
  parse(validateMessageText, value, 'notification message');

export function notificationTone(notification: DeepReadonly<Notification>): Tone {
  if (notification.kind === 'message') return notification.tone;
  const tone = catalog.operation_tones[notification.phase];
  if (!tone) throw new Error(`No notification policy for operation phase: ${notification.phase}`);
  return tone;
}

export interface CommonInput extends Partial<
  Omit<Schemas['NotificationCommon'], 'context' | 'presentation' | 'actions'>
> {
  id?: string;
  context?: Partial<Schemas['NotificationContext']>;
  presentation?: Partial<Presentation>;
  actions?: NotificationAction[];
}
export interface MessageInput extends CommonInput {
  message: string;
  tone?: MessageNotification['tone'];
}
export interface OperationInput extends CommonInput {
  message: string;
  phase?: OperationNotification['phase'];
  progress?: OperationNotification['progress'];
}
export interface MessagePatch extends CommonInput {
  message?: string;
  tone?: MessageNotification['tone'];
  phase?: never;
  progress?: never;
}
export interface OperationPatch extends CommonInput {
  message?: string;
  tone?: never;
  phase?: OperationNotification['phase'];
  progress?: OperationNotification['progress'];
}
export type NotificationPatch = MessagePatch | OperationPatch;

export function commonInput(input: CommonInput): Schemas['NotificationCommon'] {
  return {
    title: input.title ?? null,
    details: input.details ?? null,
    context: { ...catalog.common.context, ...input.context },
    scope: input.scope ?? catalog.common.scope,
    group_key: input.group_key ?? null,
    preset: input.preset ?? null,
    presentation: { ...catalog.common.presentation, ...input.presentation },
    actions: input.actions ?? [],
  };
}
