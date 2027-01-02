import type { components } from '../generated/api';
import type { IconName } from './Icon.svelte';

type Models = components['schemas'];
export type Entry = Models['DirectoryEntry'];
type Action = Models['ProfileAction'];

interface ActionDetails {
  label: string;
  outcome: string;
  warning?: string;
  destructive?: boolean;
  icon?: IconName;
}

export const actions: Record<Action, ActionDetails> = {
  level: { label: 'Change access', outcome: 'Access updated.' },
  note: { label: 'Save note', outcome: 'Note saved' },
  enable: {
    label: 'Enable',
    outcome: 'Profile enabled.',
    warning: 'Restore the previous access level. The user must sign in again.',
  },
  disable: {
    label: 'Disable',
    outcome: 'Profile disabled.',
    warning: 'Deny access to Yukibot. Keep the profile and settings.',
  },
  delete: {
    label: 'Delete',
    outcome: 'Profile deleted.',
    warning: 'Delete the profile, settings and permissions. Yuki can discover the player again.',
    destructive: true,
    icon: 'trash',
  },
  reset: { label: 'Reset settings', outcome: 'Settings reset.', destructive: true },
  block: {
    label: 'Block',
    outcome: 'Selected IDs blocked.',
    warning:
      'Delete the profile, settings and permissions. Block the selected IDs to prevent access and rediscovery. Clear any ID that belongs to someone else.',
    destructive: true,
    icon: 'disabled',
  },
  unblock: {
    label: 'Unblock',
    outcome: 'IDs released.',
    warning: 'Release the blocked IDs. Yuki can discover the player again.',
  },
  approve: {
    label: 'Approve link',
    outcome: 'Profiles merged.',
    warning:
      'Merge the player into the Discord profile. Keep the Discord user’s access and settings. You cannot undo this merge.',
  },
  reject: {
    label: 'Reject link',
    outcome: 'Link rejected.',
    warning: 'Dismiss the request. Keep the two profiles separate.',
  },
};

export const lifecycle = ['disable', 'enable', 'delete', 'block', 'unblock'] as const;
export const linkDecisions = ['reject', 'approve'] as const;

export function profileSubtitle(row: Entry): string {
  if (row.state === 'blocked') return 'Blocked IDs';
  if (!row.discord_id) return 'Game only';
  return row.discord_id === row.label ? 'Unresolved' : row.discord_id;
}

export const filters = {
  All: () => true,
  'Needs review': (u: Entry) => u.requests.length > 0,
  Registered: (u: Entry) => u.level > 0,
  Unregistered: (u: Entry) => u.level === 0,
  Manual: (u: Entry) => u.manual,
  Unresolved: (u: Entry) => u.unresolved,
  'Game only': (u: Entry) => !u.discord_id && u.state !== 'blocked',
  Disabled: (u: Entry) => u.state === 'disabled',
  Blocked: (u: Entry) => u.state === 'blocked',
};
export type ProfileFilter = keyof typeof filters;

const order = {
  Name: (a: Entry, b: Entry) => a.label.localeCompare(b.label),
  'Last seen': (a: Entry, b: Entry) => (b.last_seen ?? 0) - (a.last_seen ?? 0),
  Access: (a: Entry, b: Entry) => b.level - a.level,
};
export type ProfileOrder = keyof typeof order;
export const sortOptions = Object.keys(order);

export interface DirectoryView {
  search: string;
  filter: ProfileFilter;
  role: Entry['level'] | null;
  sort: ProfileOrder;
}

export const defaultView: Readonly<DirectoryView> = {
  search: '',
  filter: 'All',
  role: null,
  sort: 'Name',
};

const viewKey = (owner: string) => `yukibot.users.v1.${owner}`;

function isDirectoryView(
  view: unknown,
  levels: Models['UserDirectory']['levels'],
): view is DirectoryView {
  return (
    view !== null &&
    typeof view === 'object' &&
    'search' in view &&
    typeof view.search === 'string' &&
    'filter' in view &&
    typeof view.filter === 'string' &&
    Object.hasOwn(filters, view.filter) &&
    'sort' in view &&
    typeof view.sort === 'string' &&
    Object.hasOwn(order, view.sort) &&
    'role' in view &&
    (view.role === null || Object.values(levels).some((level) => level === view.role))
  );
}

export function loadDirectoryView(
  owner: string,
  levels: Models['UserDirectory']['levels'],
  storage: Pick<Storage, 'getItem'> = sessionStorage,
): DirectoryView {
  const raw = storage.getItem(viewKey(owner));
  if (raw === null) return { ...defaultView };
  const view: unknown = JSON.parse(raw);
  if (!isDirectoryView(view, levels)) throw new Error('Invalid directory view.');
  return view;
}

export function saveDirectoryView(
  owner: string,
  view: DirectoryView,
  storage: Pick<Storage, 'setItem'> = sessionStorage,
): void {
  storage.setItem(viewKey(owner), JSON.stringify(view));
}

export function sortProfiles(users: readonly Entry[], sort: ProfileOrder): Entry[] {
  const compare = order[sort];
  return [...users].sort(sort === 'Name' ? compare : (a, b) => compare(a, b) || order.Name(a, b));
}

export function filterProfiles(
  users: Entry[],
  group: ProfileFilter,
  level: Entry['level'] | null,
  search: string,
): Entry[] {
  const needle = search.trim().toLowerCase();
  if (group === 'All' && level === null && !needle) return users;
  const matches = (text: string) => text.toLowerCase().includes(needle);
  const profileId = needle.startsWith('#') ? needle.slice(1) : needle;
  const compactUuid = /^[0-9a-f]{32}$/.test(needle) ? needle : null;
  const matchesAccount = ({
    provider,
    identifier,
  }: Pick<Models['LinkedID'], 'provider' | 'identifier'>) =>
    matches(identifier) ||
    (compactUuid !== null &&
      provider === 'minecraft' &&
      identifier.replaceAll('-', '').toLowerCase() === compactUuid);
  const inGroup = filters[group];
  return users.filter(
    (user) =>
      inGroup(user) &&
      (level === null || user.level === level) &&
      (!needle ||
        String(user.profile_id) === profileId ||
        matches(user.label) ||
        user.aliases.some(matches) ||
        user.accounts.some(matchesAccount) ||
        user.requests.some(({ player, account }) => matches(player) || matchesAccount(account))),
  );
}
