import { describe, expect, it } from 'vitest';
import { discordClock } from './time';
import { appendSent, chatSnapshot, type Message, type Snapshot } from './chat';

function message(id: string, grouped = false): Message {
  return {
    id,
    author: 'Yoko',
    avatar: null,
    color: '#ffffff',
    source: 'Minecraft',
    source_kind: 'game',
    badges: [],
    timestamp: 123,
    html: 'Hello',
    copy_text: 'Hello',
    reference: null,
    assets: [],
    group_with_previous: grouped,
  };
}

const history: Snapshot = {
  messages: [message('one'), message('two', true)],
  endpoints: ['Minecraft'],
  endpoint_count: 1,
  revision: 2,
  players: null,
  status: 'Running',
};

describe('chat history', () => {
  it('rejects malformed stream messages before replacing the timeline', () => {
    expect(chatSnapshot(history)).toBe(history);
    expect(() => chatSnapshot({ ...history, messages: [{ id: 'one' }] })).toThrow('invalid data');
  });

  it('keeps the relay copy if the stream beats the send response', () => {
    expect(appendSent(history, message('two'), 2)).toBe(history);
  });

  it('restores the first visible author when the oldest message scrolls out', () => {
    const result = appendSent(history, message('three'), 2);
    expect(result.messages).toEqual([message('two'), message('three')]);
    expect(history.messages[1]?.group_with_previous).toBe(true);
  });
});

describe('chat timestamps', () => {
  const afternoon = new Date(2026, 4, 1, 13, 45, 32).getTime();

  it('uses the account hour cycle for headers and inline timestamps', () => {
    const standard = discordClock(false, 'en-US');
    const military = discordClock(true, 'en-US');
    expect(standard.message(afternoon)).toMatch(/1:45:32\sPM/);
    expect(standard.timestamp(afternoon, 't')).toMatch(/1:45\sPM/);
    expect(military.message(afternoon)).toBe('13:45:32');
    expect(military.timestamp(new Date(2026, 8, 1).getTime(), 'f')).toContain('September');
    expect(military.timestamp(afternoon, 'F')).toContain('13:45');
    expect(military.timestamp(afternoon, 's')).toContain('13:45');
    expect(military.timestamp(afternoon, 's')).not.toContain('13:45:32');
    expect(standard.timestamp(afternoon, 'S')).toMatch(/1:45:32\sPM/);
  });

  it('updates relative labels without changing absolute timestamps', () => {
    const clock = discordClock(true, 'en-US');
    expect(clock.timestamp(afternoon, 'R', afternoon - 60_000)).toBe('in 1 minute');
    expect(clock.timestamp(afternoon, 'R', afternoon + 120_000)).toBe('2 minutes ago');
    expect(clock.timestamp(afternoon, 'T', afternoon + 120_000)).toBe(clock.message(afternoon));
  });
});
