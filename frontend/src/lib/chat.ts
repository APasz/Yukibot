import type { components } from '../generated/api';
import { validateChatSnapshot } from '../generated/chat-validator';

type Schema = components['schemas'];
export type Configuration = Omit<Schema['ChatConfiguration'], 'snapshot'>;
export type Snapshot = Schema['ChatSnapshot'];
export type Message = Schema['ChatMessage'];

/** Throw synchronously so watchLive can discard a malformed stream. */
export function chatSnapshot(value: unknown): Snapshot {
  if (!validateChatSnapshot(value)) throw new Error('The chat received invalid data.');
  return value;
}

/** The relay may echo a message before its POST response reaches the composer. */
export function appendSent(snapshot: Snapshot, message: Message, limit: number): Snapshot {
  if (snapshot.messages.some((item) => item.id === message.id)) return snapshot;
  const messages = snapshot.messages.slice(Math.max(0, snapshot.messages.length + 1 - limit));
  messages.push(message);
  const first = messages[0];
  if (first?.group_with_previous) messages[0] = { ...first, group_with_previous: false };
  return { ...snapshot, messages };
}
