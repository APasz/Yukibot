export const fontSizes = [12, 13, 13.5, 14, 15, 16, 18, 20] as const;
export const tabWidths = [2, 4, 8] as const;

interface Preferences {
  font: (typeof fontSizes)[number];
  tabs: (typeof tabWidths)[number];
  wrap: boolean;
}

const defaults: Preferences = { font: 13.5, tabs: 2, wrap: true };

/** Store only display preferences. Configs can contain secrets and stay in memory. */
export function editorPreferences(userId: string) {
  const key = 'yukibot.configs.v1.' + userId;
  let value = $state.raw(defaults);
  let warning = $state('');
  try {
    const raw = localStorage.getItem(key);
    if (raw) {
      const saved: Preferences = JSON.parse(raw);
      if (
        !saved ||
        !fontSizes.includes(saved.font) ||
        !tabWidths.includes(saved.tabs) ||
        typeof saved.wrap !== 'boolean'
      )
        throw new Error('Invalid editor preferences.');
      value = { font: saved.font, tabs: saved.tabs, wrap: saved.wrap };
    }
  } catch {
    warning = 'Could not load editor preferences. Using defaults.';
  }
  return {
    get value() {
      return value;
    },
    get warning() {
      return warning;
    },
    update(change: Partial<Preferences>) {
      value = { ...value, ...change };
      try {
        localStorage.setItem(key, JSON.stringify(value));
        warning = '';
      } catch {
        warning = 'Editor preferences will only apply in this tab.';
      }
    },
  };
}

export type EditorPreferences = ReturnType<typeof editorPreferences>;
