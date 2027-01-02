import type { components } from '../generated/api';

type Schemas = components['schemas'];
export type AliasConfiguration = Schemas['AliasConfiguration'];
export type AliasProfile = Schemas['AliasProfile'];
export type AliasValues = Schemas['AliasValues'];
export type AliasSaveResult = Schemas['AliasSaveResult'];
export type AliasNotice = { tone: 'error' | 'warning'; text: string };

export const profileMessages = {
  unavailable: 'User unavailable. Showing your profile.',
  conflict: 'The profile changed. Select Reload profile to discard your draft.',
  duplicate: 'This draft already includes that alias.',
} as const;

export interface AliasDraft {
  profile: AliasProfile;
  values: AliasValues;
  createManual: boolean;
  manualDisplayName: string;
  newAlias: string;
  syncPending: boolean;
  conflicted: boolean;
}

export function emptyAliasValues(scopes: readonly string[]): AliasValues {
  return {
    display_name: '',
    general_aliases: [],
    app_aliases: Object.fromEntries(scopes.map((scope) => [scope, ''])),
    steam_id: '',
    minecraft_uuid: '',
  };
}

export function aliasValuesEqual(left: AliasValues, right: AliasValues): boolean {
  if (
    left.display_name !== right.display_name ||
    left.steam_id !== right.steam_id ||
    left.minecraft_uuid !== right.minecraft_uuid ||
    Object.keys(left.app_aliases).length !== Object.keys(right.app_aliases).length ||
    Object.entries(left.app_aliases).some(([scope, alias]) => right.app_aliases[scope] !== alias)
  )
    return false;
  const leftNames = new Set(left.general_aliases);
  const rightNames = new Set(right.general_aliases);
  return leftNames.size === rightNames.size && [...leftNames].every((name) => rightNames.has(name));
}

export function aliasDraftDirty(draft: AliasDraft): boolean {
  return (
    draft.createManual || !!draft.newAlias || !aliasValuesEqual(draft.values, draft.profile.values)
  );
}

export function aliasDraft(profile: AliasProfile): AliasDraft {
  return {
    profile,
    values: structuredClone(profile.values),
    createManual: false,
    manualDisplayName: '',
    newAlias: '',
    syncPending: false,
    conflicted: false,
  };
}

/** Refresh identity and permissions without overwriting edits made before sign-in. */
export function resumeAliasDraft(
  current: AliasProfile | null,
  saved?: AliasDraft,
): AliasDraft | null {
  if (!current) return saved?.createManual ? saved : null;
  if (!saved || current.read_only) return aliasDraft(current);
  return {
    ...saved,
    profile: current,
    createManual: false,
    conflicted:
      saved.conflicted || saved.createManual || saved.profile.revision !== current.revision,
  };
}
