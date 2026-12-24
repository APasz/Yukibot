import type { components } from '../generated/api';
import { appSettingsPageSizes } from '../generated/app-settings-page-sizes';

export const USER_SETTINGS_PATH = '/mod-web/settings';
type Schemas = components['schemas'];
export type UserSettings = Schemas['ModWebUserSettings-Output'];
export type UserSettingsConfiguration = Schemas['UserSettingsConfiguration'];
export type UserSettingsProfile = UserSettingsConfiguration['profile'];
export type SettingsSaved = (previousRevision: string, profile: UserSettingsProfile) => void;
export type UserSettingsColorOption = Schemas['UserSettingsColorOption'];
export type UserSettingsTimezoneOption = Schemas['UserSettingsTimezoneOption'];
export type SettingsSection = 'appearance' | 'user-plate' | 'regional';
export type AppSettingsPageSize = Schemas['AppSettingsPageSize'];

export const pageSizeOptions = appSettingsPageSizes.map((size) => ({
  size,
  label: size === 'all' ? 'All rows' : `${size} rows`,
}));
export const minimumPageSize = appSettingsPageSizes[0];

export function effectiveColor(settings: UserSettings, option: UserSettingsColorOption): string {
  return settings.appearance[option.key] ?? option.default;
}

export function settingsEqual(left: UserSettings, right: UserSettings): boolean {
  return (
    left.country === right.country &&
    left.pinned_currencies.length === right.pinned_currencies.length &&
    left.pinned_currencies.every((code, index) => code === right.pinned_currencies[index]) &&
    left.web_chat.use_24_hour_time === right.web_chat.use_24_hour_time &&
    left.timestamp.timezone_name === right.timestamp.timezone_name &&
    left.timestamp.format_template === right.timestamp.format_template &&
    left.timestamp.rounding_unit === right.timestamp.rounding_unit &&
    Object.entries(left.appearance).every(
      ([key, value]) => value === right.appearance[key as keyof UserSettings['appearance']],
    ) &&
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
    case 'appearance':
      return {
        ...values,
        appearance: { ...defaults.appearance, color_scheme: values.appearance.color_scheme },
      };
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
