import type { components } from '../generated/api';
import { chatHistoryLimit } from '../generated/chat-history-limit';
import { validateChatSnapshot } from '../generated/chat-validator';

type Schema = components['schemas'];
export type Configuration = Omit<Schema['ChatConfiguration'], 'snapshot'>;
export type Snapshot = Schema['ChatSnapshot'];
export type Message = Schema['ChatMessage'];

/** Throw synchronously so watchLive can discard a malformed stream. */
export function chatSnapshot(value: unknown): Snapshot {
  if (!validateChatSnapshot(value))
    throw new Error(
      'The chat received invalid data. If this page was open during an update, reload it.',
    );
  const ids = new Set<string>();
  for (const { id } of value.messages) {
    if (ids.has(id)) throw new Error('Chat history contains duplicate message IDs.');
    ids.add(id);
  }
  return value;
}

/** Prefer the relay echo. An unusable confirmation requires a fresh read, never another send. */
export function appendSent(
  snapshot: Snapshot,
  confirmation: unknown,
  limit: number,
): Snapshot | null {
  // Reuse the wire schema without validating every message already on screen.
  const update = { ...snapshot, messages: [confirmation] };
  if (!validateChatSnapshot(update)) return null;
  const message = update.messages[0]!;
  if (snapshot.messages.some((item) => item.id === message.id)) return snapshot;
  if (!Number.isInteger(limit) || limit < 1 || limit > chatHistoryLimit) return null;
  const messages = snapshot.messages.slice(Math.max(0, snapshot.messages.length + 1 - limit));
  messages.push(message);
  const first = messages[0];
  if (first?.group_with_previous) messages[0] = { ...first, group_with_previous: false };
  return { ...snapshot, messages };
}
