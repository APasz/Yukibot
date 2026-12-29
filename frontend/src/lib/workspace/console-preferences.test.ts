// @vitest-environment jsdom
import { beforeEach, expect, it } from 'vitest';
import { ConsolePreferences, consoleStorageKey } from './console-preferences.svelte';
import type { Action } from './console';

const path = { node_name: 'erin', app_name: 'example' };
const say: Action = {
  key: 'say',
  label: 'Say',
  description: 'Broadcast a message',
  requires_running: true,
  can_run: true,
  power_level_label: 'User',
  parameter: {
    label: 'Message',
    value_type_name: 'str',
    max_length: 200,
    description: null,
    choices: [],
    multiline: false,
    allows_text_input: true,
  },
  hints: {
    category: 'Messages',
    icon: 'chat',
    confirm: false,
    save_history: true,
    pinned: true,
    player_suffix: null,
  },
};
const raw: Action = {
  ...say,
  key: 'raw',
  hints: { ...say.hints, category: 'Advanced', confirm: true, save_history: false, pinned: false },
};

beforeEach(() => localStorage.clear());

it('isolates preferences by viewer, node and instance and does not persist private values', () => {
  const prefs = new ConsolePreferences('42', path);
  prefs.remember(say, 'hello');
  prefs.remember(raw, 'private');
  prefs.togglePin(raw, [say, raw]);
  expect(localStorage.getItem(prefs.key)).not.toContain('private');
  expect(new ConsolePreferences('42', path).data.pins).toEqual(['say', 'raw']);
  expect(new ConsolePreferences('43', path).data.history).toEqual([]);
  expect(new ConsolePreferences('42', { ...path, node_name: 'other' }).data.history).toEqual([]);
  expect(new ConsolePreferences('42', { ...path, app_name: 'other' }).data.history).toEqual([]);
  prefs.setRecording(raw, true);
  prefs.remember(raw, 'example');
  expect(new ConsolePreferences('42', path).data.history[0]?.value).toBe('example');
  prefs.setRecording(raw, false);
  prefs.remember(raw, 'secret');
  expect(localStorage.getItem(prefs.key)).not.toContain('secret');
});

it('keeps explicit recording overrides in both directions across reloads', () => {
  const prefs = new ConsolePreferences('42', path);
  expect(prefs.records(say)).toBe(true);
  expect(prefs.records(raw)).toBe(false);
  prefs.setRecording(say, false);
  prefs.setRecording(raw, true);
  const reloaded = new ConsolePreferences('42', path);
  expect(reloaded.records(say)).toBe(false);
  expect(reloaded.records(raw)).toBe(true);
});

it('bounds recent inputs, retains favourites, and synchronises deletions', () => {
  const prefs = new ConsolePreferences('42', path);
  prefs.remember(say, 'hello');
  prefs.toggleFavourite(prefs.data.history[0]!);
  for (let i = 0; i < 105; i++) prefs.remember(say, String(i));
  expect(prefs.data.history).toHaveLength(100);
  expect(prefs.data.history.at(-1)).toEqual({ key: 'say', value: 'hello', favourite: true });
  prefs.remember(say, 'hello');
  expect(prefs.data.history[0]?.favourite).toBe(true);
  expect(prefs.data.history.filter((item) => item.value === 'hello')).toHaveLength(1);
  const popout = new ConsolePreferences('42', path);
  popout.clearHistory();
  prefs.reload();
  expect(prefs.data.history).toEqual([]);
});

it('respects history deletion and recording changes before a popout receives storage events', () => {
  const main = new ConsolePreferences('42', path);
  main.setRecording(raw, true);
  main.remember(raw, 'forget me');
  const popup = new ConsolePreferences('42', path);
  main.clearHistory();
  main.setRecording(raw, false);

  popup.remember(raw, 'private');
  popup.setLimit(500);
  main.reload();
  expect(main.data.history).toEqual([]);
  expect(main.records(raw)).toBe(false);
  expect(main.data.limit).toBe(500);
});

it('preserves concurrent additions when a popout edits an older favourite', () => {
  const main = new ConsolePreferences('42', path);
  main.remember(say, 'hello');
  const popup = new ConsolePreferences('42', path);
  const old = popup.data.history[0]!;
  main.remember(say, 'new');
  popup.toggleFavourite(old);
  main.reload();
  expect(main.data.history.map((item) => [item.value, item.favourite])).toEqual([
    ['new', false],
    ['hello', true],
  ]);
  main.togglePin(raw, [say, raw]);
  popup.remove(old);
  main.reload();
  expect(main.data.history.map((item) => item.value)).toEqual(['new']);
  expect(main.isPinned(raw)).toBe(true);
});

it('reports damaged storage and keeps the original data untouched', () => {
  const key = consoleStorageKey('42', path);
  localStorage.setItem(key, '{}');
  const prefs = new ConsolePreferences('42', path);
  expect(prefs.warning).toBeTruthy();
  prefs.remember(say, 'local');
  expect(localStorage.getItem(key)).toBe('{}');
  expect(prefs.data.history[0]?.value).toBe('local');
});
