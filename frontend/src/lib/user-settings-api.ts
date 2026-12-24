import { api, validatedData } from './api';
import type { SettingsSaved, UserSettingsProfile } from './user-settings';

const settingsMessages = {
  413: 'Settings are too large to save.',
  422: 'Check your settings and retry.',
};

export function settingsData<T>(result: { data?: T; error?: unknown; response: Response }): T {
  return validatedData(result, settingsMessages);
}

export async function saveSettings(profile: UserSettingsProfile, onSaved?: SettingsSaved) {
  const saved = settingsData(
    await api.PUT('/api/user-settings', { body: profile, signal: AbortSignal.timeout(45000) }),
  );
  onSaved?.(profile.revision, saved);
  return saved;
}
