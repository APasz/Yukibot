import { initialValue, validationError, type EditValues, type Setting } from './settings';
import type { ScalarEdit } from './ranges';

/** Keep keystrokes local to the edited field. Only adding or removing a draft changes the map. */
export class ScalarDraft {
  value: ScalarEdit;
  readonly error: string | undefined;

  constructor(field: Setting, initial: ScalarEdit) {
    this.value = $state.raw(initial);
    this.error = $derived(
      typeof this.value === 'object' ? this.value.error : validationError(field, this.value),
    );
  }
}

export function change(
  fields: readonly Setting[],
  edits: Map<string, ScalarDraft>,
  setting: Setting,
  next: ScalarEdit | undefined,
  clear = false,
): void {
  if (!setting.can_edit) throw new Error(`${setting.label} is read-only.`);
  function set(field: Setting, value: ScalarEdit | undefined) {
    if (
      value === undefined ||
      (typeof value !== 'object' && value === initialValue(field) && !clear)
    )
      edits.delete(field.key);
    else {
      const draft = edits.get(field.key);
      if (draft) draft.value = value;
      else edits.set(field.key, new ScalarDraft(field, value));
    }
  }
  if (setting.swap_group) {
    const previous = edits.get(setting.key)?.value ?? initialValue(setting);
    const other = fields.find(
      (item) =>
        item.key !== setting.key &&
        item.swap_group === setting.swap_group &&
        (edits.get(item.key)?.value ?? initialValue(item)) === next,
    );
    if (other) set(other, previous);
  }
  set(setting, next);
}

/** Read a single game key so reactive consumers only track their own dependencies. */
export function nativeEdits(
  drafts: ReadonlyMap<string, ScalarDraft>,
  rangeBases: ReadonlyMap<string, string>,
): EditValues {
  return {
    get(key) {
      const owner = rangeBases.get(key);
      const draft = drafts.get(owner ?? key)?.value;
      if (typeof draft !== 'object') return draft;
      if (draft.spread === undefined) return;
      const value = owner ? draft.spread : draft.values[0];
      if (value !== initialValue(owner ? draft.extra : draft.base)) return value;
    },
  };
}
