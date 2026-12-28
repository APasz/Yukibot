import { describe, expect, it } from 'vitest';
import {
  changePreset,
  emptyPreview,
  newEntry,
  previewEvents,
  renderPlan,
  template,
  type PreviewEvent,
  type PreviewResult,
} from './chat-preview';
import { discordClock } from './time';
import { appendSent, chatSnapshot, type Message, type Snapshot } from './chat';

function message(id: string, grouped = false): Message {
  return {
    id,
    author: 'Yoko',
    avatar: null,
    avatar_fallback: null,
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
    addressed_to_viewer: false,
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
    expect(() => chatSnapshot({ ...history, messages: [message('one'), message('one')] })).toThrow(
      'duplicate message IDs',
    );
    expect(() =>
      chatSnapshot({ ...history, messages: [{ ...message('one'), timestamp: 1e20 }] }),
    ).toThrow('invalid data');
  });

  it('reuses the timeline for status changes and keeps validating every snapshot', () => {
    const update = { ...structuredClone(history), players: '1 online', revision: 3 };
    const snapshot = chatSnapshot(update, history);
    expect(snapshot).toEqual(update);
    expect(snapshot.messages).toBe(history.messages);
    expect(() =>
      chatSnapshot({ ...update, messages: [message('one'), message('one')] }, history),
    ).toThrow('duplicate message IDs');
  });

  it('reuses unchanged rows by ID as history rolls, including after regrouping', () => {
    const previous = { ...history, messages: [...history.messages, message('three')] };
    const update = { ...history, messages: [message('two'), message('three'), message('four')] };
    const snapshot = chatSnapshot(update, previous);
    expect(snapshot).toEqual(update);
    expect(snapshot.messages[0]).not.toBe(previous.messages[1]);
    expect(snapshot.messages[1]).toBe(previous.messages[2]);
    expect(previous.messages[1]?.group_with_previous).toBe(true);
  });

  it('picks up edits to the text and nested assets of existing messages', () => {
    const previous = structuredClone(history);
    previous.messages[1]!.assets.push({ label: 'map', url: null });
    const update = structuredClone(previous);
    update.messages[0]!.html = 'Updated';
    update.messages[1]!.assets[0]!.label = 'world';
    expect(chatSnapshot(update, previous)).toEqual(update);
  });

  it('keeps the relay copy if the stream beats the send response', () => {
    expect(appendSent(history, message('two'), 2)).toBe(history);
  });

  it('requests fresh history when an accepted post cannot be displayed', () => {
    expect(appendSent(history, undefined, 2)).toBeNull();
    expect(appendSent(history, { id: 'three' }, 2)).toBeNull();
    expect(appendSent(history, { ...message('three'), color: '#12_345' }, 2)).toBeNull();
    expect(appendSent(history, message('three'), 0)).toBeNull();
    expect(appendSent(history, { ...message('three'), timestamp: Infinity }, 2)).toBeNull();
  });

  it('restores the first visible author when the oldest message scrolls out', () => {
    const result = appendSent(history, message('three'), 2);
    expect(result?.messages).toEqual([message('two'), message('three')]);
    expect(history.messages[1]?.group_with_previous).toBe(true);
  });
});

describe('chat timestamps', () => {
  const afternoon = new Date(2026, 4, 1, 13, 45, 32).getTime();

  it('uses the account hour cycle for headers and inline timestamps', () => {
    const standard = discordClock(false, 'en-US');
    const military = discordClock(true, 'en-US');
    expect(standard.message(afternoon)).toMatch(/1:45\sPM/);
    expect(standard.timestamp(afternoon, 'T')).toMatch(/1:45:32\sPM/);
    expect(military.message(afternoon)).toBe('13:45');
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
    expect(clock.timestamp(afternoon, 'T', afternoon + 120_000)).toBe('13:45:32');
  });
});

describe('chat preview', () => {
  function rendered(events: PreviewEvent[]): PreviewResult[] {
    return events.map(({ id }, index) => ({
      message: message(id, index > 0),
      grouping: index ? 'grouped' : 'first',
      event_json: '{}',
    }));
  }

  it('keeps repeated scenarios independent and preserves custom fields on event changes', () => {
    const source = template('Text', {
      author: 'Sam',
      reference: { kind: 'reply', author: 'Taylor', content: 'Hello' },
    });
    const first = newEntry(source);
    const second = newEntry(source);
    expect(first.id).not.toBe(second.id);
    expect(first.sample.reference).not.toBe(second.sample.reference);
    changePreset(first, 'Bot started');
    expect(first.sample).toMatchObject({ author: 'Sam', author_kind: 'system', source: 'system' });
    expect(second.sample.body.kind).toBe('text');
    expect(source.sample).toEqual(second.sample);
  });

  it('recalculates timestamps from the gaps after reordering and omits hidden metadata', () => {
    const first = newEntry(template('Text', { link_label: 'unused', source_label: 'unused' }, 30));
    const second = newEntry(template('Text', {}, 0));
    const third = newEntry(template('Text', {}, 120));
    const events = previewEvents([first, second, third], 100);
    expect(events.map(({ timestamp }) => timestamp)).toEqual([100, 100, 220]);
    expect(events[0]).toMatchObject({ source_label: null, link_label: null });
    expect(previewEvents([third, first, second], 100).map(({ timestamp }) => timestamp)).toEqual([
      100, 130, 130,
    ]);
    expect(first.sample.link_label).toBe('unused');
  });

  it.each([-1, 0.5, NaN])('rejects an invalid gap of %s seconds', (delay) => {
    expect(() => previewEvents([newEntry(), newEntry(template('Text', {}, delay))], 100)).toThrow(
      'Event 2',
    );
  });

  it('only renders the changed window and keeps the existing grouping of the context row', () => {
    const entries = Array.from({ length: 6 }, () => newEntry());
    const events = previewEvents(entries, 100);
    const initial = renderPlan(events, emptyPreview).merge(rendered(events));
    const changed = events.map((event, index) =>
      index === 3 ? { ...event, author: 'Sam' } : event,
    );
    const plan = renderPlan(changed, initial);
    expect(plan.offset).toBe(2);
    expect(plan.batch).toEqual(changed.slice(2, 5));
    const next = plan.merge(rendered(plan.batch));
    expect(next.results[2]).toBe(initial.results[2]);
    expect(next.results[4]).not.toBe(initial.results[4]);
    expect(next.results[5]).toBe(initial.results[5]);
    const unchanged = renderPlan(changed, next);
    expect(unchanged.batch).toEqual([]);
    expect(unchanged.merge([])).toBe(next);
  });

  it('refreshes just the new neighbours when inserting and deleting a zero-gap event', () => {
    const entries = Array.from({ length: 5 }, () => newEntry());
    const events = previewEvents(entries, 100);
    const initial = renderPlan(events, emptyPreview).merge(rendered(events));
    entries.splice(1, 0, newEntry(template('Text', {}, 0)));
    const expanded = previewEvents(entries, 100);
    const insert = renderPlan(expanded, initial);
    expect(insert.batch).toEqual(expanded.slice(0, 3));
    const after = insert.merge(rendered(insert.batch));
    expect(after.results).toEqual(rendered(expanded));
    expect(after.results[3]).toBe(initial.results[2]);
    const remove = renderPlan(events, after);
    expect(remove.batch).toEqual(events.slice(0, 2));
    expect(remove.merge(rendered(remove.batch))).toEqual(initial);
  });

  it('appends with context, truncates locally, and rejects out-of-order results', () => {
    const events = previewEvents([newEntry(), newEntry(), newEntry()], 100);
    const prefix = events.slice(0, 2);
    const initial = renderPlan(prefix, emptyPreview).merge(rendered(prefix));
    const plan = renderPlan(events, initial);
    expect(plan.batch).toEqual(events.slice(1));
    expect(() => plan.merge(rendered(plan.batch).reverse())).toThrow('does not match');
    const next = plan.merge(rendered(plan.batch));
    expect(next.results).toEqual(rendered(events));
    const truncate = renderPlan(prefix, next);
    expect(truncate.batch).toEqual([]);
    expect(truncate.merge([])).toEqual(initial);
  });
});
