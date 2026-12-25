import { describe, expect, it } from 'vitest';
import { Draft } from './draft.svelte';
import {
  checkNames,
  countNames,
  formatNames,
  indexNames,
  lineCount,
  orderedIndices,
  parseNames,
  presentation,
  type Group,
} from './names';

const group: Group = {
  group_id: 'example:somewhere',
  label: 'Example · Names',
  source_path: 'names.txt',
  names: ['Ada', 'Bob', 'Ada'],
  revision: 'a'.repeat(64),
  supports_commas: true,
  allow_empty: true,
  restart_required: false,
  forbidden_characters: '',
};

describe('Names editor', () => {
  it('round trips quoted names, punctuation, Unicode, and duplicate positions', () => {
    const values = ['雪', 'Smith, Alex', 'Dr "Fox"', '👩‍🚀', 'Mary\u00a0Jane', '雪', '\ufeffBob'];
    const text = formatNames(values);
    const parsed = parseNames(text);
    expect(parsed.names).toEqual(values);
    expect(parsed.spans.map(({ start, end }) => text.slice(start, end))).toEqual(text.split('\n'));
    expect(parseNames(' ⛺,  "He said ""hello""" ,\r\n\n,Ada\u2028Bob').names).toEqual([
      '⛺',
      'He said "hello"',
      'Ada',
      'Bob',
    ]);
    expect(parseNames(' , \n\r\n""').names).toEqual([]);
    expect(parseNames('👋, Ann\r\n  Bob   ').spans.at(-1)).toEqual({ start: 11, end: 14, line: 2 });
  });

  it('counts empty and unfinished lines for the raw editor gutter', () => {
    expect(lineCount('')).toBe(1);
    expect(lineCount('Ada, Bob\n\n"unfinished\n')).toBe(4);
    const text = 'Ada\u2028Bob\u2029Cid\nDeb';
    expect(lineCount(text)).toBe(2);
    expect(parseNames(text).spans.map((span) => span.line)).toEqual([1, 1, 1, 2]);
  });

  it.each(['"unfinished', '"" trailing', '"two\nlines"', 'x\u0000y', 'x\ud800', 'x\ty'])(
    'rejects invalid text %j without keeping a partial result',
    (bad) => {
      const { error, names } = parseNames('Ada, ' + bad);
      expect(error).toBeTruthy();
      expect(names).toEqual([]);
    },
  );

  it('uses provider rules even for an unknown group', () => {
    expect(presentation(group)).toMatchObject({ provider: 'Example', title: 'Names', icon: 'tag' });
    expect(checkNames(group, [])).toEqual({});
    expect(checkNames({ ...group, allow_empty: false }, []).error).toBeTruthy();
    expect(checkNames({ ...group, comment_prefix: '#' }, ['# ignored']).error).toBeTruthy();
    expect(
      checkNames({ ...group, forbidden_characters: '\uffff' }, ['ab\uffff']).error,
    ).toBeTruthy();
    expect(checkNames(group, ['A, B']).warning).toBeUndefined();
    const fixed = { ...group, supports_commas: false };
    expect(checkNames(fixed, ['A, B']).warning).toBeTruthy();
    expect(checkNames(fixed, [', ,']).error).toBeTruthy();
    expect(checkNames(fixed, ['A\t, B']).error).toContain('control characters');
  });

  it('sorts and filters by source position without changing weights or save order', () => {
    const names = ['Ada', 'Bob', 'Ada', 'Ada'];
    const { positions, added, removed } = indexNames(names, countNames(['Ada', 'Bob', 'Cid']));
    expect([...added]).toEqual([2, 3]);
    expect(removed).toBe(1);
    expect(positions.get('Ada')).toEqual([0, 2, 3]);
    expect(orderedIndices(names, positions, 'descending', false)).toEqual([1, 0, 2, 3]);
    expect(orderedIndices(names, positions, 'duplicates', false)).toEqual([0, 2, 3]);
    expect(orderedIndices(names, positions, 'duplicates', true)).toEqual([0]);
    expect(orderedIndices(names, positions, 'original', false)).toEqual([0, 1, 2, 3]);
  });

  it('compares repeated edits against the reviewed counts without consuming them', () => {
    const draft = new Draft(group);
    expect(draft.index.added.size).toBe(0);
    draft.edit('Ada, Ada, Ada');
    expect([...draft.index.added]).toEqual([2]);
    expect(draft.index.removed).toBe(1);
    draft.edit('Ada, Bob, Ada, Bob');
    expect([...draft.index.added]).toEqual([3]);
    expect(draft.index.removed).toBe(0);
    draft.refresh({ ...group, revision: 'b'.repeat(64), names: ['Bob', 'Bob'] });
    expect([...draft.index.added]).toEqual([3]);
    draft.keep();
    expect([...draft.index.added]).toEqual([0, 2]);
  });

  it('preserves invalid drafts and never approves a revision silently', () => {
    const draft = new Draft(group);
    draft.edit('Ada, Bob, Ada');
    expect(draft.dirty).toBe(false);
    draft.edit('"incomplete');
    expect(draft.issues.error).toBeTruthy();
    const next = { ...group, revision: 'b'.repeat(64), names: ['Cid'] };
    draft.refresh(next);
    expect(draft.text).toBe('"incomplete');
    expect(draft.group).toBe(group);
    expect(draft.latest).toBe(next);
    draft.edit(['New']);
    expect(draft.conflict).toBeTruthy();
    draft.keep();
    expect(draft.conflict).toBeUndefined();
    expect(draft.group).toBe(next);
    expect(draft.names).toEqual(['New']);
    draft.reset();
    expect(draft.names).toEqual(['Cid']);
    expect(draft.pending).toBe(false);
    draft.refresh(group);
    expect(draft.names).toEqual(group.names);
  });

  it('requires explicit review after a failed write even if the next read has the same revision', () => {
    const draft = new Draft(group);
    draft.edit('Ada');
    draft.conflict = 'reload';
    draft.refresh(group);
    expect(draft.latest).toEqual(group);
    expect(draft.text).toBe('Ada');
    expect(() => draft.refresh({ ...group, group_id: 'other' })).toThrow('different');
  });
});
