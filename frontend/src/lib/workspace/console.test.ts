import { expect, it } from 'vitest';
import {
  outputLines,
  recall,
  type Output,
  emptyFeed,
  receiveOutput,
  addAction,
  logTone,
} from './console';

function frame(lines: string[], append = true, truncated = false): Output {
  return { connection: 'Live', append, running: true, lines, truncated };
}

it('bounds the output tail without deduplicating repeated log lines', () => {
  const lines = ['start', 'tick'];
  expect(outputLines(lines, frame(['tick']), 2)).toEqual(['tick', 'tick']);
  expect(outputLines(lines, frame(['1', '2', '3']), 2)).toEqual(['2', '3']);
  expect(outputLines(lines, frame([]), 2)).toBe(lines);
  expect(outputLines(lines, frame(['restart'], false), 2)).toEqual(['restart']);
  expect(outputLines(lines, frame([], false), 2)).toEqual([]);
});

function field(value: string, selectionStart = value.length, selectionEnd = selectionStart) {
  return { value, selectionStart, selectionEnd };
}

it('recalls newest first, stops at the oldest and restores the draft', () => {
  const history = ['recent', 'older'];
  const first = recall(field('draft'), history, 'ArrowUp');
  expect(first?.value).toBe('recent');
  const last = recall(field('recent'), history, 'ArrowUp', first?.cursor);
  expect(last?.value).toBe('older');
  expect(recall(field('older'), history, 'ArrowUp', last?.cursor)).toEqual(last);
  expect(recall(field('older'), history, 'ArrowDown', last?.cursor)).toEqual(first);
  expect(recall(field('recent'), history, 'ArrowDown', first?.cursor)).toEqual({
    value: 'draft',
    cursor: undefined,
  });
  expect(recall(field('edited'), history, 'ArrowDown', first?.cursor)).toBeUndefined();
});

it('leaves text selection and multiline cursor movement to the browser', () => {
  const history = ['a\nb'];
  expect(recall(field('abc', 1, 2), history, 'ArrowUp')).toBeUndefined();
  expect(recall(field('first\nlast'), history, 'ArrowUp')).toBeUndefined();
  const first = recall(field('first\nlast', 2), history, 'ArrowUp');
  expect(first?.value).toBe('a\nb');
  expect(recall(field('a\nb', 0), history, 'ArrowDown', first?.cursor)).toBeUndefined();
  expect(recall(field('a\nb'), history, 'ArrowDown', first?.cursor)?.value).toBe('first\nlast');
});

it('merges replies and stdout by arrival and reconciles the rolling tail only on reconnect', () => {
  const initial = receiveOutput(emptyFeed, frame(['a', 'b', 'c'], false), 3, 6, true);
  const command = addAction(initial, 6, 'command', 'status');
  const next = receiveOutput(command, frame(['c'], true, true), 3, 6, false);
  const reply = addAction(next, 6, 'reply', 'online', 'success');
  const replay = receiveOutput(reply, frame(['b', 'c', 'c'], false, true), 3, 6, true);
  expect(replay.rows).toBe(reply.rows);
  const resumed = receiveOutput(replay, frame(['c', 'c', 'd'], false, true), 3, 6, true);
  expect(resumed.rows.map((r) => r.text)).toEqual(['b', 'c', 'status', 'c', 'online', 'd']);
  expect(resumed.sequence).toBe(7);
  const reset = receiveOutput(resumed, frame(['d'], false), 3, 6, true);
  expect(reset.rows.map((r) => r.text)).toEqual(['status', 'online', 'd']);
  const rotated = receiveOutput(resumed, frame(['c', 'c', 'd'], false), 3, 6, false);
  expect(rotated.rows.map((r) => r.text)).toEqual(['status', 'online', 'c', 'c', 'd']);
});

it('recognises a replaced log exactly as long as the tail on reconnect', () => {
  const old = receiveOutput(emptyFeed, frame(['a', 'b'], false), 2, 5, true);
  const reply = addAction(old, 5, 'reply', 'saved');
  const fresh = receiveOutput(reply, frame(['b', 'c'], false), 2, 5, true);
  expect(fresh.rows.map((row) => row.text)).toEqual(['saved', 'b', 'c']);
  const rolling = receiveOutput(old, frame(['c'], true, true), 2, 5, false);
  const restarted = receiveOutput(rolling, frame(['b', 'c'], false), 2, 5, true);
  expect(restarted.rows.map((row) => row.text)).toEqual(['b', 'c']);
});

it('keeps a clear local across reconnects, and ignores transport-only frames', () => {
  const initial = receiveOutput(emptyFeed, frame(['hello', 'second'], false), 4, 4, true);
  const cleared = { ...initial, rows: [] };
  const connecting = receiveOutput(
    cleared,
    { ...frame([], false), running: null, connection: 'Connecting' },
    4,
    4,
    true,
  );
  expect(connecting).toBe(cleared);
  const resumed = receiveOutput(connecting, frame(['hello', 'second', 'third'], false), 4, 4, true);
  expect(resumed.rows.map((r) => r.text)).toEqual(['third']);
  expect(addAction(resumed, 1, 'reply', 'done').rows).toHaveLength(1);
});

it.each([
  ['[12:01:23] [Server thread/WARN]: issue', 'warning'],
  ['2026-12-21T19:40:00.200 ERR missing file', 'error'],
  ['  5.032 Warning MultiplayerManager.cpp:42', 'warning'],
  ['LogFactoryGame: Error: failed', 'error'],
  ['[ERROR] <script>alert(1)</script>', 'error'],
  ['[12:01:23] [Server thread/INFO]: Alex said ERROR', 'normal'],
  ['0 errors detected', 'normal'],
])('only recognises explicit severity tokens in %s', (line, tone) =>
  expect(logTone(line)).toBe(tone),
);
