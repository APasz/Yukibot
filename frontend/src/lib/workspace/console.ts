import type { components } from '../../generated/api';

type Schemas = components['schemas'];
export type Catalog = Schemas['ConsoleConfiguration'];
export type Output = Schemas['ConsoleOutput'];

export type Action = Catalog['actions'][number];

export function outputLines(previous: readonly string[], update: Output, limit: number) {
  if (update.lines.length > limit) return update.lines.slice(-limit);
  if (!update.append || update.lines.length === limit) return update.lines;
  if (!update.lines.length) return previous;
  return previous
    .slice(Math.max(0, previous.length + update.lines.length - limit))
    .concat(update.lines);
}

export type Cursor = { index: number; draft: string };

/** At the ends of multiline input, arrows recall history and then restore the original draft. */
export function recall(
  input: Pick<HTMLInputElement, 'value' | 'selectionStart' | 'selectionEnd'>,
  entries: readonly string[],
  direction: 'ArrowUp' | 'ArrowDown',
  cursor?: Cursor,
) {
  const { value, selectionStart: caret, selectionEnd } = input;
  if (!entries.length || caret == null || caret !== selectionEnd) return;
  const up = direction === 'ArrowUp';
  if ((up ? value.slice(0, caret) : value.slice(caret)).includes('\n')) return;
  const current = cursor && entries[cursor.index] === value ? cursor : undefined;
  if (!up && !current) return;
  const index = Math.min(entries.length - 1, (current?.index ?? -1) + (up ? 1 : -1));
  const draft = current?.draft ?? value;
  return { value: entries[index] ?? draft, cursor: index < 0 ? undefined : { index, draft } };
}

export type FeedEntry = {
  id: number;
  kind: 'output' | 'command' | 'reply';
  tone: 'normal' | 'warning' | 'error' | 'success';
  text: string;
};
export type Feed = {
  sequence: number;
  rows: readonly FeedEntry[];
  tail: readonly string[];
  truncated: boolean;
};
export const emptyFeed: Feed = { sequence: 0, rows: [], tail: [], truncated: false };

// Match explicit log levels only. Player chat and free text can mention errors too.
const levelPrefix =
  /^(?:(?:\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:[.,]\d+)?Z?|\d+\.\d+)\s+|\[[\d.: -]+\]\s*)?(?:\[[^\]\r\n]{1,80}\/|\[|Log\w+:\s*)?(ERR(?:OR)?|FATAL|EXC|WRN|WARN(?:ING)?)\b(?=[\]:\s]|$)/i;
export function logTone(line: string): FeedEntry['tone'] {
  const token = levelPrefix.exec(line.trimStart())?.[1];
  return token ? (/^w/i.test(token) ? 'warning' : 'error') : 'normal';
}

export function addAction(
  feed: Feed,
  limit: number,
  kind: 'command' | 'reply',
  text: string,
  tone: FeedEntry['tone'] = 'normal',
): Feed {
  const id = feed.sequence + 1;
  const rows = feed.rows.slice(Math.max(0, feed.rows.length + 1 - limit));
  rows.push({ id, kind, text, tone });
  return { ...feed, sequence: id, rows };
}

/** Reconcile a fresh subscription with the last server tail, independently of local Clear. */
function overlap(previous: readonly string[], next: readonly string[]) {
  for (let length = Math.min(previous.length, next.length); length > 0; length--) {
    const start = previous.length - length;
    let i = 0;
    while (i < length && previous[start + i] === next[i]) i++;
    if (i === length) return length;
  }
  return 0;
}

export function receiveOutput(
  feed: Feed,
  update: Output,
  serverLimit: number,
  limit: number,
  reconnect: boolean,
): Feed {
  if (update.running === null) return feed;
  const tail = outputLines(feed.tail, update, serverLimit);
  const { truncated } = update;
  const reconcile = reconnect && !update.append && (!feed.truncated || truncated);
  const match = reconcile ? overlap(feed.tail, tail) : 0;
  const shared =
    (truncated && tail.length === serverLimit) || match === feed.tail.length ? match : 0;
  const lines = update.append ? update.lines : tail.slice(shared);
  // A log rotation invalidates stdout only. Command replies have a separate origin.
  const previous =
    update.append || shared ? feed.rows : feed.rows.filter((row) => row.kind !== 'output');
  if (!lines.length && previous === feed.rows) return { ...feed, tail, truncated };
  let sequence = feed.sequence;
  const rows = previous.slice(Math.max(0, previous.length + lines.length - limit));
  for (const text of lines.slice(-limit))
    rows.push({ id: ++sequence, kind: 'output', tone: logTone(text), text });
  return { tail, rows, sequence, truncated };
}

export function feedText(entry: FeedEntry) {
  return entry.kind === 'command' ? '> ' + entry.text : entry.text;
}
