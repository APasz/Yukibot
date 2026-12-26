import type { operations } from '../../../generated/api';
import type { Schema } from './catalogue';

export type WorkshopState = Schema['WorkshopState'];
export type WorkshopEdit =
  operations['workspace_edit_workshop']['requestBody']['content']['application/json'];
export type WorkshopMode = 'collection' | 'add' | 'clients';

export function collectionAction(workshop: WorkshopState) {
  return workshop.collection_id ? 'Edit collection' : 'Set collection';
}

/** The node validates Steam IDs. Preserve order and precision when pasting a list. */
export function clientChanges(text: string, saved: readonly string[]) {
  const ids = text.match(/[^\s,]+/g) ?? [];
  const next = new Set(ids);
  const kept = saved.reduce((count, id) => (next.has(id) ? count + 1 : count), 0);
  const changed = ids.length !== saved.length || ids.some((id, i) => saved[i] !== id);
  const problem =
    !ids.length && text.trim()
      ? 'Enter Workshop IDs or clear the field to remove all client downloads.'
      : next.size !== ids.length
        ? 'Each Workshop ID can appear only once.'
        : '';
  return { ids, added: next.size - kept, removed: saved.length - kept, changed, problem };
}
