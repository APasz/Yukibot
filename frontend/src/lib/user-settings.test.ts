import { describe, expect, it } from 'vitest';
import { defaultDateTime } from '../generated/date-time';
import { defaultPowerButtons } from '../generated/power-buttons';
import {
  effectiveColor,
  resetSettingsSection,
  settingsEqual,
  type UserSettings,
} from './user-settings';

const defaults: UserSettings = {
  recipe_grid: { columns: null, rows: null, slot_size: null },
  appearance: {
    workspace_mode: 'auto',
    app_settings_page_size: 32,
    hidden_value_style: 'segments',
    color_scheme: 'current',
    tooltip_above_on_touch_device: true,
    power_buttons: { ...defaultPowerButtons },
    primary_color_hex: null,
    positive_color_hex: null,
    warning_color_hex: null,
    negative_color_hex: null,
    info_color_hex: null,
  },
  user_plate: { pins: [{ action: 'settings', icon_only: false }], avatar_action: 'aliases' },
  web_chat: { ...defaultDateTime },
  timestamp: { timezone_name: 'UTC', style: 's', starred: [], rounding_unit: 'S' },
  country: null,
  pinned_currencies: [],
  pinned_drink_units: [],
  unit_converter: { significant_figures: 8, categories: [] },
};

function editedSettings(): UserSettings {
  const values = structuredClone(defaults);
  values.appearance.color_scheme = 'dark';
  values.appearance.workspace_mode = 'compact';
  values.appearance.app_settings_page_size = 'all';
  values.appearance.hidden_value_style = 'single_stroke';
  values.appearance.primary_color_hex = '#22C55E';
  values.appearance.tooltip_above_on_touch_device = false;
  values.user_plate.pins.push({ action: 'about', icon_only: true });
  values.web_chat.use_24_hour_time = false;
  values.timestamp = {
    timezone_name: 'Australia/Melbourne',
    style: 'F',
    starred: ['R', 'T'],
    rounding_unit: 'MI',
  };
  values.country = 'AU';
  values.pinned_currencies = ['JPY', 'USD'];
  values.pinned_drink_units = ['FI', 'CH'];
  values.unit_converter = {
    significant_figures: 10,
    categories: [
      { category: 'length', source: 'km', pinned: ['ft', 'mi'] },
      { category: 'mass', source: 'kg', pinned: [] },
    ],
  };
  return values;
}

describe('settings drafts', () => {
  it('tracks a date-only change and restores the regional defaults', () => {
    const draft = structuredClone(defaults);
    draft.web_chat.date_format = 'year_month_day';
    expect(settingsEqual(draft, defaults)).toBe(false);
    const reset = resetSettingsSection(draft, defaults, 'regional');
    expect(settingsEqual(reset, defaults)).toBe(true);
    expect(reset.web_chat).not.toBe(defaults.web_chat);
  });

  it('tracks each power control and resets the draft without sharing defaults', () => {
    const changes = {
      home_start_stop: 'solid',
      app_start_stop: 'muted_fill',
      app_kill: 'neon',
      home_stop_error: true,
    } satisfies UserSettings['appearance']['power_buttons'];
    for (const [key, value] of Object.entries(changes)) {
      const draft = structuredClone(defaults);
      Object.assign(draft.appearance.power_buttons, { [key]: value });
      expect(settingsEqual(draft, defaults)).toBe(false);
      const reset = resetSettingsSection(draft, defaults, 'appearance');
      expect(settingsEqual(reset, defaults)).toBe(true);
      expect(reset.appearance.power_buttons).not.toBe(defaults.appearance.power_buttons);
    }
  });

  it('resets only the selected section and preserves preferences outside the editor', () => {
    const original = editedSettings();
    const appearance = resetSettingsSection(original, defaults, 'appearance');
    expect(appearance.appearance.primary_color_hex).toBeNull();
    expect(appearance.appearance.workspace_mode).toBe('auto');
    expect(appearance.appearance.app_settings_page_size).toBe(32);
    expect(appearance.appearance.hidden_value_style).toBe('segments');
    expect(appearance.appearance.color_scheme).toBe('dark');
    expect(appearance.country).toBe('AU');
    const regional = resetSettingsSection(original, defaults, 'regional');
    expect(regional.timestamp).toEqual({
      timezone_name: 'UTC',
      style: 'F',
      starred: ['R', 'T'],
      rounding_unit: 'MI',
    });
    expect(regional.country).toBeNull();
    expect(regional.pinned_currencies).toEqual(original.pinned_currencies);
    expect(regional.pinned_drink_units).toEqual(original.pinned_drink_units);
    expect(regional.unit_converter).toEqual(original.unit_converter);
    expect(regional.web_chat.use_24_hour_time).toBe(true);
    expect(regional.appearance).toEqual(original.appearance);
    const plate = resetSettingsSection(original, defaults, 'user-plate');
    expect(plate.user_plate.pins).toEqual(defaults.user_plate.pins);
    plate.user_plate.pins.push({ action: 'currency', icon_only: false });
    expect(defaults.user_plate.pins).toEqual([{ action: 'settings', icon_only: false }]);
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
    same.user_plate.pins.reverse();
    expect(settingsEqual(values, same)).toBe(true);
    same.appearance.primary_color_hex = null;
    expect(settingsEqual(values, same)).toBe(false);
    expect(settingsEqual(defaults, structuredClone(defaults))).toBe(true);
  });

  it('detects changes to pinned action labels without changing the selection', () => {
    const values = structuredClone(defaults);
    values.user_plate.pins[0]!.icon_only = true;
    expect(settingsEqual(values, defaults)).toBe(false);
  });

  it('tracks the avatar action independently of pins and resets it with the user plate', () => {
    const values = structuredClone(defaults);
    for (const action of ['home', 'currency', 'log_out', null] as const) {
      values.user_plate.avatar_action = action;
      expect(settingsEqual(values, defaults)).toBe(false);
      expect(resetSettingsSection(values, defaults, 'user-plate')).toEqual(defaults);
    }
  });

  it('tracks comparison pins and timestamp stars in saved order', () => {
    const values = editedSettings();
    values.pinned_currencies.reverse();
    expect(settingsEqual(values, editedSettings())).toBe(false);
    values.pinned_currencies.reverse();
    values.pinned_drink_units.reverse();
    expect(settingsEqual(values, editedSettings())).toBe(false);
    values.pinned_drink_units.reverse();
    values.timestamp.starred.reverse();
    expect(settingsEqual(values, editedSettings())).toBe(false);
  });

  it('retains the recipe grid when resetting appearance', () => {
    const values = structuredClone(defaults);
    values.recipe_grid.slot_size = 42;
    expect(settingsEqual(values, defaults)).toBe(false);
    expect(resetSettingsSection(values, defaults, 'appearance').recipe_grid).toEqual(
      values.recipe_grid,
    );
  });

  it('compares unit precision, remembered sources and pin order independently of category order', () => {
    const original = editedSettings();
    const values = editedSettings();
    const [length] = values.unit_converter.categories;
    if (!length) throw new Error('Missing length preferences.');
    values.unit_converter.categories.reverse();
    expect(settingsEqual(values, original)).toBe(true);
    length.pinned.reverse();
    expect(settingsEqual(values, original)).toBe(false);
    length.pinned.reverse();
    length.source = 'm';
    expect(settingsEqual(values, original)).toBe(false);
    length.source = 'km';
    values.unit_converter.significant_figures++;
    expect(settingsEqual(values, original)).toBe(false);
  });
});
