import { validateAliasProfile } from '../generated/alias-validator.js';
import type { AliasDraft } from './aliases';

type DraftStorage = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>;
const storageKey = (ownerId: string): string => `yukibot-alias-drafts:v1:${ownerId}`;

function object(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function parseDraft(value: unknown): AliasDraft {
  if (!object(value) || !validateAliasProfile(value.profile))
    throw new Error('Invalid saved alias profile.');
  const { profile, createManual, manualDisplayName, newAlias, syncPending, conflicted } = value;
  const edited = { ...profile, values: value.values };
  if (
    !validateAliasProfile(edited) ||
    typeof createManual !== 'boolean' ||
    typeof manualDisplayName !== 'string' ||
    typeof newAlias !== 'string' ||
    typeof syncPending !== 'boolean' ||
    typeof conflicted !== 'boolean'
  )
    throw new Error('Invalid saved alias draft.');
  return {
    profile,
    values: edited.values,
    createManual,
    manualDisplayName,
    newAlias,
    syncPending,
    conflicted,
  };
}

export function saveAliasDrafts(
  ownerId: string,
  selectedId: string,
  drafts: ReadonlyMap<string, AliasDraft>,
  storage: DraftStorage = sessionStorage,
): void {
  storage.setItem(
    storageKey(ownerId),
    JSON.stringify({ version: 1, selectedId, drafts: [...drafts.values()] }),
  );
}

/** Consume drafts only after validating the complete account-specific snapshot. */
export function restoreAliasDrafts(
  ownerId: string,
  storage: DraftStorage = sessionStorage,
): { selectedId: string; drafts: Map<string, AliasDraft> } | null {
  const key = storageKey(ownerId);
  const raw = storage.getItem(key);
  if (raw === null) return null;
  const value: unknown = JSON.parse(raw);
  if (
    !object(value) ||
    value.version !== 1 ||
    typeof value.selectedId !== 'string' ||
    !Array.isArray(value.drafts)
  )
    throw new Error('Invalid saved aliases workspace.');
  const entries: unknown[] = value.drafts;
  const drafts = new Map<string, AliasDraft>();
  for (const entry of entries) {
    const draft = parseDraft(entry);
    if (drafts.has(draft.profile.user_id)) throw new Error('Duplicate saved alias draft.');
    drafts.set(draft.profile.user_id, draft);
  }
  storage.removeItem(key);
  return { selectedId: value.selectedId, drafts };
}
