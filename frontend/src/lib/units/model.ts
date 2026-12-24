import type { components } from '../../generated/api';
import type { UserSettings } from '../user-settings';

type Schemas = components['schemas'];
export type Configuration = Schemas['UnitConfiguration'];
export type Calculation = Schemas['UnitCalculation'];
export type UnitRequest = Schemas['UnitRequest'];
export type Unit = Schemas['UnitOption'];
export type Category = Schemas['UnitCategory'];
export type Preferences = UserSettings['unit_converter'];
type CategorySettings = Preferences['categories'][number];

export function updateCategory(
  settings: Preferences,
  category: Category,
  patch: Partial<Pick<CategorySettings, 'pinned' | 'source'>>,
): Preferences {
  const categories = settings.categories.slice();
  const index = categories.findIndex((item) => item.category === category);
  const current = categories[index] ?? { category, source: null, pinned: [] };
  const next = { ...current, ...patch };
  if (index < 0) categories.push(next);
  else categories[index] = next;
  return { ...settings, categories };
}

export function groupBySystem(units: readonly Unit[]) {
  const groups = new Map<Unit['system'], Unit[]>();
  for (const unit of units) {
    const group = groups.get(unit.system);
    if (group) group.push(unit);
    else groups.set(unit.system, [unit]);
  }
  return groups;
}

export function filterUnits(
  units: readonly Unit[],
  query: string,
  system: Unit['system'] | '',
  pinned: readonly string[] | undefined,
) {
  const text = query.trim().toLowerCase();
  if (!text && !system && !pinned) return units;
  return units.filter(
    (unit) =>
      (!system || unit.system === system) &&
      (!pinned || pinned.includes(unit.code)) &&
      (!text || unit.name.toLowerCase().includes(text) || unit.symbol.toLowerCase().includes(text)),
  );
}
