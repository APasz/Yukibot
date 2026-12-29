import { newDrink, type Configuration, type Draft } from './model';

export type Editor = {
  displayUnit: string;
  lastKind: Draft['kind'];
  remember: boolean;
  drafts: Draft[];
  finalVolume: string;
};

export type SaveAction = 'edit' | 'toggle';

type Limits = Pick<Configuration, 'default_unit' | 'max_rows' | 'max_expression_length'> & {
  definitions: readonly Pick<Configuration['definitions'][number], 'unit' | 'is_convertible'>[];
};

export const storageKey = (owner: string) => 'yukibot-standard-drinks:v1:' + owner;

export function emptyEditor(unit: string, lastKind?: Draft['kind'], remember = false): Editor {
  const draft = newDrink(unit, lastKind);
  return {
    displayUnit: unit,
    lastKind: draft.kind,
    remember,
    drafts: [draft],
    finalVolume: '',
  };
}

function isObject(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value);
}

function isKind(value: unknown): value is Draft['kind'] {
  return value === 'beverage' || value === 'standard_drinks';
}

function readPreferences(owner: string) {
  const raw = localStorage.getItem(storageKey(owner));
  if (raw === null) return null;
  const saved: unknown = JSON.parse(raw);
  if (!isObject(saved)) throw new Error('Invalid drink preferences.');
  return saved;
}

export function loadEditor(owner: string, config: Limits): Editor {
  const saved = readPreferences(owner);
  if (!saved) return emptyEditor(config.default_unit);
  const units = new Set(config.definitions.filter((d) => d.is_convertible).map((d) => d.unit));
  const unit = (value: unknown): value is string => typeof value === 'string' && units.has(value);
  const expression = (value: unknown): value is string =>
    typeof value === 'string' && value.length <= config.max_expression_length;
  if (!isKind(saved.lastKind) || !unit(saved.displayUnit))
    throw new Error('Invalid drink preferences.');
  const { lastKind, displayUnit, entries } = saved;
  if (entries === undefined) {
    return { ...emptyEditor(config.default_unit, lastKind), displayUnit };
  }
  if (
    !isObject(entries) ||
    !expression(entries.finalVolume) ||
    !Array.isArray(entries.drafts) ||
    !entries.drafts.length ||
    entries.drafts.length > config.max_rows
  )
    throw new Error('Invalid saved drinks.');
  const drafts = entries.drafts.map((row: unknown): Draft => {
    if (
      !isObject(row) ||
      !isKind(row.kind) ||
      !isObject(row.beverage) ||
      row.beverage.kind !== 'beverage' ||
      !isObject(row.standard_drinks) ||
      row.standard_drinks.kind !== 'standard_drinks'
    )
      throw new Error('Invalid saved drink type.');
    const { volume_millilitres, alcohol_by_volume_percent } = row.beverage;
    const { from_unit, amount } = row.standard_drinks;
    if (
      !unit(from_unit) ||
      !expression(amount) ||
      !expression(volume_millilitres) ||
      !expression(alcohol_by_volume_percent)
    )
      throw new Error('Invalid saved drink values.');
    return {
      kind: row.kind,
      beverage: { kind: 'beverage', volume_millilitres, alcohol_by_volume_percent },
      standard_drinks: { kind: 'standard_drinks', from_unit, amount },
    };
  });
  return { displayUnit, lastKind, remember: true, drafts, finalVolume: entries.finalVolume };
}

export function remembersDrinks(owner: string): boolean {
  return readPreferences(owner)?.entries !== undefined;
}

/** An edit can arrive before another tab's storage event. Only the toggle can change consent. */
export function saveEditor(owner: string, editor: Editor, action: SaveAction): boolean {
  const { displayUnit, lastKind, remember } = editor;
  if (action === 'edit' && remembersDrinks(owner) !== remember) return false;
  const entries = remember ? { drafts: editor.drafts, finalVolume: editor.finalVolume } : undefined;
  localStorage.setItem(storageKey(owner), JSON.stringify({ displayUnit, lastKind, entries }));
  return true;
}
