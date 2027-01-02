import { describe, expect, it } from 'vitest';
import { aliasDraft, emptyAliasValues } from './aliases';
import { restoreAliasDrafts, saveAliasDrafts } from './alias-drafts';

function storage() {
  const values = new Map<string, string>();
  return {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => {
      values.set(key, value);
    },
    removeItem: (key: string) => {
      values.delete(key);
    },
  };
}

describe('alias drafts across authentication', () => {
  it('preserves multiple drafts, unadded text, and manual profiles for the same account', () => {
    const session = storage();
    const first = aliasDraft({
      user_id: '42',
      label: 'Finch',
      is_manual: false,
      read_only: false,
      revision: null,
      values: emptyAliasValues(['minecraft']),
    });
    first.values.display_name = 'Unsaved name';
    first.newAlias = 'Not yet added';
    const second = {
      ...structuredClone(first),
      profile: { ...first.profile, user_id: '123', is_manual: true },
      createManual: true,
      manualDisplayName: 'Manual user',
    };
    saveAliasDrafts(
      '42',
      '123',
      new Map([
        ['42', first],
        ['123', second],
      ]),
      session,
    );
    expect(restoreAliasDrafts('7', session)).toBeNull();
    expect(restoreAliasDrafts('42', session)).toEqual({
      selectedId: '123',
      drafts: new Map([
        ['42', first],
        ['123', second],
      ]),
    });
    expect(restoreAliasDrafts('42', session)).toBeNull();
  });

  it('rejects corrupt snapshots without consuming them', () => {
    const session = storage();
    const draft = aliasDraft({
      user_id: '42',
      label: 'Finch',
      is_manual: false,
      read_only: false,
      revision: null,
      values: emptyAliasValues([]),
    });
    saveAliasDrafts('42', '42', new Map([['42', draft]]), session);
    const key = 'yukibot-alias-drafts:v1:42';
    session.setItem(
      key,
      session.getItem(key)!.replace('"syncPending":false', '"syncPending":"false"'),
    );
    expect(() => restoreAliasDrafts('42', session)).toThrow('Invalid saved alias draft');
    expect(session.getItem(key)).not.toBeNull();
  });
});
