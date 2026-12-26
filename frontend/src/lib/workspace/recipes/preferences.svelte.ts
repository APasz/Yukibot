import { untrack } from 'svelte';
import { api, ApiError, errorMessage, sessionExpired } from '../../api';
import { resource } from '../../resource.svelte';
import { redirectToSignIn } from '../../signin';
import { saveSettings, settingsData } from '../../user-settings-api';
import { sameRecipeGrid, type UserSettingsProfile } from '../../user-settings';
import type { Grid } from './inventory';

export function gridPreferences(enabled: () => boolean, userId: string, initial: () => Grid) {
  let profile = $state.raw<UserSettingsProfile>();
  let grid = $state.raw<Grid>(untrack(initial));
  let pending = $state(false);
  let failure = $state('');
  let conflict = $state(false);
  let write: Promise<void> | undefined;

  // A workspace refresh may bring in settings saved elsewhere. An open editor
  // uses the revision of the account profile it loaded, including pending changes.
  $effect(() => {
    const saved = initial();
    if (untrack(() => !enabled() && !pending && !failure)) grid = saved;
  });

  const account = resource('recipe grid settings', enabled, async (signal) => {
    await untrack(() => write);
    signal.throwIfAborted();
    const config = settingsData(await api.GET('/api/user-settings/config', { signal }));
    signal.throwIfAborted();
    if (config.identity.user_id !== userId)
      throw new Error('Account changed. Reload the workspace.');
    profile = config.profile;
    grid = profile.values.recipe_grid;
    failure = '';
    conflict = false;
    return true;
  });

  // A second change during a save must use the revision returned by the first.
  async function flush() {
    pending = true;
    failure = '';
    try {
      while (profile && !sameRecipeGrid(profile.values.recipe_grid, grid)) {
        const next = grid;
        const saved = await saveSettings({
          revision: profile.revision,
          values: { ...profile.values, recipe_grid: next },
        });
        profile = saved.profile;
        if (grid === next) grid = profile.values.recipe_grid;
      }
    } catch (reason) {
      if (sessionExpired(reason)) return redirectToSignIn();
      conflict = reason instanceof ApiError && reason.status === 409;
      failure = errorMessage(reason);
    } finally {
      pending = false;
    }
  }
  function update(next: Grid) {
    if (!profile || conflict || account.failed || account.loading || !enabled()) return;
    grid = next;
    if (!pending) write = flush();
  }
  return {
    get grid() {
      return grid;
    },
    get pending() {
      return pending;
    },
    get disabled() {
      return !profile || account.failed || account.loading || conflict;
    },
    get failure() {
      return failure;
    },
    get conflict() {
      return conflict;
    },
    get retry() {
      return account.retry;
    },
    update,
    reload: account.reload,
  };
}
