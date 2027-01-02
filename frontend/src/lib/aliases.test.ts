import { describe, expect, it } from 'vitest';
import {
  aliasDraft,
  aliasDraftDirty,
  aliasValuesEqual,
  emptyAliasValues,
  resumeAliasDraft,
} from './aliases';

describe('alias drafts', () => {
  const profile = {
    user_id: '42',
    label: 'Finch',
    is_manual: false,
    read_only: false,
    revision: 'a'.repeat(64),
    values: emptyAliasValues(['minecraft', 'factorio']),
  };
  it('isolates edits and discard baselines', () => {
    const draft = aliasDraft(profile);
    draft.values.general_aliases.push('New alias');
    draft.values.app_aliases.minecraft = 'Miner';
    expect(profile.values.general_aliases).toEqual([]);
    expect(profile.values.app_aliases.minecraft).toBe('');
    expect(aliasDraftDirty(draft)).toBe(true);
    expect(aliasDraftDirty(aliasDraft(profile))).toBe(false);
  });
  it('tracks unadded input and manual creation as unsaved', () => {
    const draft = aliasDraft(profile);
    draft.newAlias = 'Not added yet';
    expect(aliasDraftDirty(draft)).toBe(true);
    draft.newAlias = '';
    draft.createManual = true;
    expect(aliasDraftDirty(draft)).toBe(true);
  });
  it('refreshes the profile name and access before it restores edits', () => {
    const saved = aliasDraft(profile);
    saved.newAlias = 'Unfinished';
    const renamed = { ...profile, label: 'New name', level_label: 'User' };
    expect(resumeAliasDraft(renamed, saved)).toEqual({ ...saved, profile: renamed });
    const restricted = { ...renamed, read_only: true };
    expect(resumeAliasDraft(restricted, saved)).toEqual(aliasDraft(restricted));
    expect(resumeAliasDraft(null, saved)).toBeNull();
    expect(resumeAliasDraft({ ...renamed, revision: 'b'.repeat(64) }, saved)?.conflicted).toBe(
      true,
    );
  });
  it('restores a new draft only if the profile is still missing', () => {
    const manual = { ...aliasDraft({ ...profile, revision: null }), createManual: true };
    expect(resumeAliasDraft(null, manual)).toBe(manual);
    expect(resumeAliasDraft(profile, manual)).toMatchObject({
      profile,
      createManual: false,
      conflicted: true,
    });
  });
  it('compares alias sets and app mappings independently of display order', () => {
    const left = { ...profile.values, general_aliases: ['Finch', 'Bird'] };
    const right = {
      ...profile.values,
      app_aliases: { factorio: '', minecraft: '' },
      general_aliases: ['Bird', 'Finch'],
    };
    expect(aliasValuesEqual(left, right)).toBe(true);
    expect(aliasValuesEqual(left, { ...right, steam_id: '123' })).toBe(false);
    expect(aliasValuesEqual(left, { ...right, general_aliases: ['Bird', 'Other'] })).toBe(false);
    expect(aliasValuesEqual(left, { ...right, app_aliases: { minecraft: '' } })).toBe(false);
    expect(aliasValuesEqual(left, { ...right, app_aliases: { minecraft: '', valheim: '' } })).toBe(
      false,
    );
  });
});
