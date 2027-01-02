import type { components } from '../generated/api';
import { appSettingsPageSizes } from '../generated/app-settings-page-sizes';
import { sameValue } from './json';

export const USER_SETTINGS_PATH = '/mod-web/settings';
export const timeFormatChoice = { label: 'Time format', options: ['12-hour', '24-hour'] } as const;
type Schemas = components['schemas'];
export type UserSettings = Schemas['ModWebUserSettings-Output'];
export type UserSettingsConfiguration = Schemas['UserSettingsConfiguration'];
export type UserSettingsProfile = UserSettingsConfiguration['profile'];
export type UserSettingsSaveResult = Schemas['UserSettingsSaveResult'];
export type SettingsSaved = (previousRevision: string, saved: UserSettingsSaveResult) => void;
export type UserSettingsColorOption = Schemas['UserSettingsColorOption'];
export type UserSettingsTimezoneOption = Schemas['TimezoneSelectionOption'];
export type SettingsSection = 'appearance' | 'user-plate' | 'regional';
export type AppSettingsPageSize = Schemas['AppSettingsPageSize'];
export type HiddenValueStyle = Schemas['HiddenValueStyle'];

export const pageSizeOptions = appSettingsPageSizes.map((size) => ({
  size,
  label: size === 'all' ? 'All rows' : `${size} rows`,
}));
export const minimumPageSize = appSettingsPageSizes[0];

export function savedConfiguration(
  current: UserSettingsConfiguration,
  { profile, identity, avatar_actions }: UserSettingsSaveResult,
): UserSettingsConfiguration {
  return { ...current, profile, identity, avatar_actions };
}

export function effectiveColor(settings: UserSettings, option: UserSettingsColorOption): string {
  return settings.appearance[option.key] ?? option.default;
}

function samePins(left: string[], right: string[]): boolean {
  return left.length === right.length && left.every((code, index) => code === right[index]);
}

function sameUnitSettings(
  left: UserSettings['unit_converter'],
  right: UserSettings['unit_converter'],
): boolean {
  return (
    left.significant_figures === right.significant_figures &&
    left.categories.length === right.categories.length &&
    left.categories.every(({ category, source, pinned }) => {
      const other = right.categories.find((item) => item.category === category);
      return other?.source === source && samePins(pinned, other.pinned);
    })
  );
}

export function sameRecipeGrid(
  left: UserSettings['recipe_grid'],
  right: UserSettings['recipe_grid'],
) {
  return (
    left.columns === right.columns && left.rows === right.rows && left.slot_size === right.slot_size
  );
}

export function settingsEqual(left: UserSettings, right: UserSettings): boolean {
  return (
    left.country === right.country &&
    samePins(left.pinned_currencies, right.pinned_currencies) &&
    samePins(left.pinned_drink_units, right.pinned_drink_units) &&
    sameUnitSettings(left.unit_converter, right.unit_converter) &&
    sameRecipeGrid(left.recipe_grid, right.recipe_grid) &&
    left.web_chat.use_24_hour_time === right.web_chat.use_24_hour_time &&
    left.timestamp.timezone_name === right.timestamp.timezone_name &&
    left.timestamp.style === right.timestamp.style &&
    samePins(left.timestamp.starred, right.timestamp.starred) &&
    left.timestamp.rounding_unit === right.timestamp.rounding_unit &&
    sameValue(left.appearance, right.appearance) &&
    left.user_plate.avatar_action === right.user_plate.avatar_action &&
    left.user_plate.icon_only === right.user_plate.icon_only &&
    left.user_plate.visible_actions.length === right.user_plate.visible_actions.length &&
    left.user_plate.visible_actions.every((value) =>
      right.user_plate.visible_actions.includes(value),
    )
  );
}

export function resetSettingsSection(
  values: UserSettings,
  defaults: UserSettings,
  section: SettingsSection,
): UserSettings {
  switch (section) {
    case 'appearance': {
      const appearance = structuredClone(defaults.appearance);
      appearance.color_scheme = values.appearance.color_scheme;
      return { ...values, appearance };
    }
    case 'user-plate':
      return { ...values, user_plate: structuredClone(defaults.user_plate) };
    case 'regional':
      return {
        ...values,
        country: defaults.country,
        web_chat: { ...defaults.web_chat },
        timestamp: { ...values.timestamp, timezone_name: defaults.timestamp.timezone_name },
      };
  }
}
