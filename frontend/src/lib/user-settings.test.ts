import { describe, expect, it } from 'vitest';
import {
  effectiveColor,
  resetSettingsSection,
  settingsEqual,
  type UserSettings,
} from './user-settings';

const defaults: UserSettings = {
  appearance: {
    workspace_mode: 'auto',
    app_settings_page_size: 32,
    color_scheme: 'current',
    tooltip_above_on_touch_device: true,
    primary_color_hex: null,
    positive_color_hex: null,
    warning_color_hex: null,
    negative_color_hex: null,
    info_color_hex: null,
  },
  user_plate: { visible_actions: ['settings'], icon_only: false },
  web_chat: { use_24_hour_time: true },
  timestamp: { timezone_name: 'UTC', format_template: '<t:{}:s>', rounding_unit: 'S' },
  country: null,
  pinned_currencies: [],
};

function editedSettings(): UserSettings {
  const values = structuredClone(defaults);
  values.appearance.color_scheme = 'dark';
  values.appearance.workspace_mode = 'compact';
  values.appearance.app_settings_page_size = 'all';
  values.appearance.primary_color_hex = '#22C55E';
  values.appearance.tooltip_above_on_touch_device = false;
  values.user_plate.visible_actions = ['about', 'settings'];
  values.user_plate.icon_only = true;
  values.web_chat.use_24_hour_time = false;
  values.timestamp = {
    timezone_name: 'Australia/Melbourne',
    format_template: '<t:{}:F>',
    rounding_unit: 'MI',
  };
  values.country = 'AU';
  values.pinned_currencies = ['JPY', 'USD'];
  return values;
}

describe('settings drafts', () => {
  it('resets only the selected section and preserves preferences outside the editor', () => {
    const original = editedSettings();
    const appearance = resetSettingsSection(original, defaults, 'appearance');
    expect(appearance.appearance.primary_color_hex).toBeNull();
    expect(appearance.appearance.workspace_mode).toBe('auto');
    expect(appearance.appearance.app_settings_page_size).toBe(32);
    expect(appearance.appearance.color_scheme).toBe('dark');
    expect(appearance.country).toBe('AU');
    const regional = resetSettingsSection(original, defaults, 'regional');
    expect(regional.timestamp).toEqual({
      timezone_name: 'UTC',
      format_template: '<t:{}:F>',
      rounding_unit: 'MI',
    });
    expect(regional.country).toBeNull();
    expect(regional.pinned_currencies).toEqual(original.pinned_currencies);
    expect(regional.web_chat.use_24_hour_time).toBe(true);
    expect(regional.appearance).toEqual(original.appearance);
    const plate = resetSettingsSection(original, defaults, 'user-plate');
    expect(plate.user_plate.visible_actions).toEqual(['settings']);
    expect(plate.user_plate.icon_only).toBe(false);
    plate.user_plate.visible_actions.push('currency');
    expect(defaults.user_plate.visible_actions).toEqual(['settings']);
    expect(original).toEqual(editedSettings());
  });

  it('keeps info independent of the accent and honours explicit overrides', () => {
    const values = editedSettings();
    const option = {
      key: 'info_color_hex',
      label: 'Info colour',
      default: '#60A5FA',
    } as const;
    expect(effectiveColor(values, option)).toBe(option.default);
    values.appearance.info_color_hex = '#FFFFFF';
    expect(effectiveColor(values, option)).toBe('#FFFFFF');
    expect(effectiveColor(defaults, option)).toBe(option.default);
  });

  it('compares selections without treating click order as a preference', () => {
    const values = editedSettings();
    const same = editedSettings();
    same.user_plate.visible_actions.reverse();
    expect(settingsEqual(values, same)).toBe(true);
    same.appearance.primary_color_hex = null;
    expect(settingsEqual(values, same)).toBe(false);
    expect(settingsEqual(defaults, structuredClone(defaults))).toBe(true);
  });

  it('detects changes to pinned action labels without changing the selection', () => {
    const values = structuredClone(defaults);
    values.user_plate.icon_only = true;
    expect(settingsEqual(values, defaults)).toBe(false);
  });

  it('preserves currency pin order as a preference', () => {
    const values = editedSettings();
    values.pinned_currencies.reverse();
    expect(settingsEqual(values, editedSettings())).toBe(false);
  });
});
