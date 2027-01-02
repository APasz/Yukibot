import { describe, expect, it } from 'vitest';
import {
  defaultView,
  filterProfiles,
  loadDirectoryView,
  profileSubtitle,
  saveDirectoryView,
  sortProfiles,
  type Entry,
} from './users';

const robin: Entry = {
  profile_id: 1,
  revision: 0,
  discord_id: '42',
  avatar_hash: null,
  label: 'Robin',
  level: 10,
  state: 'active',
  manual: false,
  unresolved: false,
  first_seen: null,
  last_seen: 42,
  last_login: null,
  last_game: null,
  note: 'Private note',
  actions: [],
  aliases: ['Builder'],
  accounts: [{ kind: 'discord', provider: 'discord', identifier: '42' }],
  requests: [
    {
      request_id: 7,
      source_id: 3,
      player: 'Heron',
      account: { provider: 'steam', identifier: '76561198000000001' },
    },
  ],
};
const guest: Entry = {
  ...robin,
  profile_id: 98765,
  discord_id: null,
  label: 'Ash',
  level: 0,
  aliases: [],
  last_seen: null,
  requests: [],
  accounts: [
    { kind: 'game', provider: 'minecraft', identifier: '12345678-1234-1234-1234-123456789abc' },
  ],
};
const blocked: Entry = {
  ...guest,
  profile_id: 3,
  label: 'Player 3',
  state: 'blocked',
  accounts: [{ kind: 'platform', provider: 'steam', identifier: '76561198000000002' }],
};
const users = [robin, blocked, guest];

describe('directory preferences', () => {
  const levels = { Guest: guest.level, User: robin.level };

  it('restores search, filters and sort for the current tab and account', () => {
    const tab = new Map<string, string>();
    const session = {
      getItem: (key: string) => tab.get(key) ?? null,
      setItem: (key: string, value: string) => tab.set(key, value),
    };
    const view = { search: 'Ash', role: guest.level, filter: 'Game only', sort: 'Access' } as const;
    saveDirectoryView('42', view, session);
    expect(loadDirectoryView('42', levels, session)).toEqual(view);
    expect(loadDirectoryView('7', levels, session)).toEqual(defaultView);
    expect(loadDirectoryView('42', levels, { getItem: () => null })).toEqual(defaultView);
  });

  it.each([{ filter: 'toString' }, { role: 999 }, { sort: 'Unknown' }, { search: false }])(
    'rejects invalid stored settings %o',
    (change) => {
      const session = { getItem: () => JSON.stringify({ ...defaultView, ...change }) };
      expect(() => loadDirectoryView('42', levels, session)).toThrow('Invalid directory view');
    },
  );
});

describe('profile directory', () => {
  it('sorts without changing the source and breaks ties by name', () => {
    expect(sortProfiles(users, 'Name')).toEqual([guest, blocked, robin]);
    expect(sortProfiles(users, 'Access')).toEqual([robin, guest, blocked]);
    expect(sortProfiles(users, 'Last seen')).toEqual([robin, guest, blocked]);
    expect(users).toEqual([robin, blocked, guest]);
  });

  it.each(['roBIN', '  builder ', '42', 'Heron', '7656119'])(
    'finds a pending profile by %s',
    (search) => {
      expect(filterProfiles(users, 'Needs review', robin.level, search)).toEqual([robin]);
    },
  );

  it.each(['98765', '#98765', '12345678123412341234123456789ABC'])(
    'finds a profile by its internal ID or compact Minecraft UUID (%s)',
    (search) => {
      expect(filterProfiles(users, 'All', null, search)).toEqual([guest]);
    },
  );

  it('excludes notes from search and treats guest access as a filter', () => {
    expect(filterProfiles(users, 'All', null, 'Private note')).toEqual([]);
    expect(filterProfiles(users, 'All', 0, '')).toEqual([blocked, guest]);
    expect(filterProfiles(users, 'Game only', null, '789ABC')).toEqual([guest]);
  });

  it('distinguishes game profiles, blocked IDs and unresolved Discord IDs', () => {
    expect(profileSubtitle(guest)).toBe('Game only');
    expect(profileSubtitle(blocked)).toBe('Blocked IDs');
    expect(profileSubtitle({ ...robin, label: '42', unresolved: true })).toBe('Unresolved');
  });
});
