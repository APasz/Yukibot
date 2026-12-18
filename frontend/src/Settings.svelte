<script lang="ts">
  import { onMount } from 'svelte';
  import AppShell from './lib/AppShell.svelte';
  import ColorPicker from './lib/ColorPicker.svelte';
  import Icon from './lib/Icon.svelte';
  import TimezoneInput from './lib/TimezoneInput.svelte';
  import { api, ApiError, errorMessage, requireData, sessionExpired } from './lib/api';
  import { redirectToSignIn, signInHref } from './lib/signin';
  import {
    effectiveColor,
    resetSettingsSection,
    settingsEqual,
    USER_SETTINGS_PATH,
    type SettingsSection,
    type UserSettings,
    type UserSettingsConfiguration,
    type UserSettingsTimezoneOption,
  } from './lib/user-settings';

  let configuration = $state.raw<UserSettingsConfiguration | null>(null);
  let draft = $state<UserSettings | null>(null);
  let loading = $state(true);
  let saving = $state(false);
  let error = $state<string | null>(null);
  let status = $state('Saved');
  let conflicted = $state(false);
  let expired = $state(false);
  let saveBarHeight = $state(0);
  let appearanceResetRevision = $state(0);
  let timezoneResult = $state.raw<{
    query: string;
    options: UserSettingsTimezoneOption[];
    error: boolean;
  } | null>(null);
  let timezoneController: AbortController | null = null;
  const currentTimezones = $derived(
    timezoneResult?.query === draft?.timestamp.timezone_name ? timezoneResult : null,
  );
  const expiredSessionMessage = 'Sign in in another tab to save. Your draft is kept.';
  const dirty = $derived(
    configuration !== null && draft !== null && !settingsEqual(draft, configuration.profile.values),
  );

  function settingsData<T>(result: { data?: T; error?: unknown; response: Response }): T {
    const messages: Partial<Record<number, string>> = {
      413: 'Settings are too large to save.',
      422: 'Check your settings and retry.',
    };
    const error = result.error;
    if (error && typeof error === 'object' && 'detail' in error) {
      if (typeof error.detail === 'string') messages[result.response.status] = error.detail;
      else if (Array.isArray(error.detail)) {
        const details: unknown[] = error.detail;
        const errors = details.flatMap((issue) =>
          issue && typeof issue === 'object' && 'msg' in issue && typeof issue.msg === 'string'
            ? [issue.msg.replace(/^Value error, /, '')]
            : [],
        );
        if (errors.length) messages[result.response.status] = errors.join(' ');
      }
    }
    return requireData(result, messages);
  }

  async function load(): Promise<void> {
    if (saving || (configuration && !conflicted)) return;
    loading = true;
    error = null;
    try {
      const nextPath = new URLSearchParams(window.location.search).get('next_path');
      configuration = settingsData(
        await api.GET('/api/user-settings/config', {
          params: { query: nextPath ? { next_path: nextPath } : {} },
          signal: AbortSignal.timeout(15000),
        }),
      );
      draft = structuredClone(configuration.profile.values);
      appearanceResetRevision += 1;
      conflicted = false;
      expired = false;
      status = 'Saved';
    } catch (cause) {
      expired = sessionExpired(cause);
      if (expired && !dirty) redirectToSignIn();
      else error = expired ? expiredSessionMessage : errorMessage(cause);
    } finally {
      loading = false;
    }
  }

  async function loadTimezones(query: string): Promise<void> {
    timezoneController?.abort();
    const controller = new AbortController();
    timezoneController = controller;
    try {
      const options = settingsData(
        await api.GET('/api/user-settings/timezones', {
          params: { query: { query } },
          signal: AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]),
        }),
      );
      if (!controller.signal.aborted) {
        timezoneResult = { query, options, error: false };
      }
    } catch {
      if (!controller.signal.aborted) timezoneResult = { query, options: [], error: true };
    }
  }

  $effect(() => {
    if (!draft) return;
    const query = draft.timestamp.timezone_name;
    const timer = window.setTimeout(() => void loadTimezones(query), 180);
    return () => {
      window.clearTimeout(timer);
      timezoneController?.abort();
    };
  });

  onMount(() => {
    void load();
    return () => timezoneController?.abort();
  });

  function discard(): void {
    if (!configuration || saving) return;
    draft = structuredClone(configuration.profile.values);
    appearanceResetRevision += 1;
    error = null;
    expired = false;
    status = 'Discarded';
  }

  function reset(section: SettingsSection): void {
    if (!configuration || !draft || saving) return;
    draft = resetSettingsSection($state.snapshot(draft), configuration.defaults, section);
    if (section === 'appearance') appearanceResetRevision += 1;
    if (!conflicted && !expired) error = null;
  }

  async function save(event: SubmitEvent): Promise<void> {
    event.preventDefault();
    if (!configuration || !draft || saving || !dirty || conflicted) return;
    saving = true;
    error = null;
    expired = false;
    try {
      const result = settingsData(
        await api.PUT('/api/user-settings', {
          body: { values: $state.snapshot(draft), revision: configuration.profile.revision },
          signal: AbortSignal.timeout(45000),
        }),
      );
      configuration = { ...configuration, profile: result.profile, identity: result.identity };
      draft = structuredClone(result.profile.values);
      status = 'Saved';
    } catch (cause) {
      conflicted = cause instanceof ApiError && cause.status === 409;
      expired = sessionExpired(cause);
      error = expired
        ? expiredSessionMessage
        : conflicted
          ? 'Settings changed elsewhere. Reload replaces your draft.'
          : errorMessage(cause);
    } finally {
      saving = false;
    }
  }
</script>

<svelte:head><title>Settings · Yukibot</title></svelte:head>
<svelte:window
  onbeforeunload={(event) => {
    if (dirty || saving) event.preventDefault();
  }}
/>

<AppShell identity={configuration?.identity ?? null} currentPage={USER_SETTINGS_PATH}>
  <div class="settings-page" style:--save-bar-height={`${saveBarHeight}px`}>
    <header class="settings-heading">
      <a class="back-link" href={configuration?.return_href ?? '/mod-web'}
        ><Icon name="arrow-left" />Back</a
      >
      <h1>Settings</h1>
    </header>
    {#if !configuration}
      {#if loading}<p role="status">Loading…</p>
      {:else}<div class="panel load-error">
          <p role="alert">{error}</p>
          <button onclick={() => void load()}><Icon name="refresh" />Retry</button>
        </div>{/if}
    {:else if draft}
      <form onsubmit={save} aria-busy={saving || loading}>
        <div class="settings-content">
          <section
            class="panel panel-stack settings-section flush-section"
            id="appearance"
            aria-labelledby="appearance-heading"
          >
            <div class="section-heading panel-heading">
              <h2 id="appearance-heading">Appearance</h2>
              <div class="panel-actions action-group">
                <button
                  type="button"
                  aria-label="Reset appearance"
                  disabled={saving || loading}
                  onclick={() => reset('appearance')}>Reset</button
                >
              </div>
            </div>
            <fieldset class="appearance-controls" disabled={saving || loading}>
              <legend class="sr-only">Appearance preferences</legend>
              <div class="colour-grid">
                {#each configuration.colors as option}
                  <div class="colour-field">
                    <label for={`settings-${option.key}`}
                      >{option.label.replace(' colour', '')}</label
                    >
                    <ColorPicker
                      id={`settings-${option.key}`}
                      label={option.label}
                      value={effectiveColor(draft, option)}
                      embedded
                      disabled={saving || loading}
                      isDefault={draft.appearance[option.key] === null}
                      resetRevision={appearanceResetRevision}
                      onchange={(value) => {
                        if (draft) draft.appearance[option.key] = value;
                      }}
                      onreset={() => {
                        if (draft) draft.appearance[option.key] = null;
                      }}
                    />
                  </div>
                {/each}
              </div>
              <label class="selection-row">
                <input
                  type="checkbox"
                  class="sr-only"
                  bind:checked={draft.appearance.tooltip_above_on_touch_device}
                />
                <span>Touch tooltips above controls</span>
              </label>
            </fieldset>
          </section>

          <section
            class="panel panel-stack settings-section flush-section"
            id="user-plate"
            aria-labelledby="plate-heading"
          >
            <div class="section-heading panel-heading">
              <h2 id="plate-heading">Pinned Actions</h2>
              <div class="panel-actions action-group">
                <button
                  type="button"
                  class="pin-display-toggle"
                  aria-label="Icon only for pinned actions"
                  aria-pressed={draft.user_plate.icon_only}
                  disabled={saving || loading}
                  onclick={() => {
                    if (draft) draft.user_plate.icon_only = !draft.user_plate.icon_only;
                  }}>Icon only</button
                >
                <button
                  type="button"
                  aria-label="Reset pinned actions"
                  disabled={saving || loading}
                  onclick={() => reset('user-plate')}>Reset</button
                >
              </div>
            </div>
            <fieldset disabled={saving || loading}>
              <legend class="sr-only">Pinned actions</legend>
              <div class="action-grid">
                {#each configuration.actions as option}
                  <label class="selection-row action-choice">
                    <input
                      type="checkbox"
                      class="sr-only"
                      value={option.value}
                      bind:group={draft.user_plate.visible_actions}
                    />
                    <Icon name={option.icon} />
                    <span>{option.label}</span>
                  </label>
                {/each}
              </div>
            </fieldset>
          </section>

          <section
            class="panel panel-stack settings-section flush-section regional-section"
            id="regional"
            aria-labelledby="regional-heading"
          >
            <div class="section-heading panel-heading">
              <h2 id="regional-heading">Regional</h2>
              <div class="panel-actions action-group">
                <button
                  type="button"
                  aria-label="Reset regional"
                  disabled={saving || loading}
                  onclick={() => reset('regional')}>Reset</button
                >
              </div>
            </div>
            <fieldset disabled={saving || loading}>
              <legend class="sr-only">Regional preferences</legend>
              <div class="regional-grid">
                <label class="regional-field">
                  <span class="regional-label" id="settings-country-label">Country</span>
                  <select aria-labelledby="settings-country-label" bind:value={draft.country}>
                    <option value={null}>Not set</option>
                    {#each configuration.countries as country}<option value={country.value}
                        >{country.label}</option
                      >{/each}
                  </select>
                </label>
                <div class="regional-field">
                  <div class="regional-label timezone-heading">
                    <label id="settings-timezone-label" for="settings-timezone">Timezone</label>
                    <span class="hint" id="timezone-hint"
                      >{currentTimezones?.error
                        ? 'Suggestions unavailable. Enter a timezone.'
                        : 'City, abbreviation or UTC offset.'}</span
                    >
                  </div>
                  <TimezoneInput
                    id="settings-timezone"
                    labelledby="settings-timezone-label"
                    describedby="timezone-hint"
                    bind:value={draft.timestamp.timezone_name}
                    options={currentTimezones?.options ?? []}
                    status={!currentTimezones
                      ? 'loading'
                      : currentTimezones.error
                        ? 'unavailable'
                        : 'ready'}
                    disabled={saving || loading}
                  />
                </div>
                <label class="regional-field">
                  <span class="regional-label" id="settings-time-format-label">Time format</span>
                  <select
                    aria-labelledby="settings-time-format-label"
                    bind:value={draft.web_chat.use_24_hour_time}
                  >
                    <option value={true}>24-hour · 14:30</option><option value={false}
                      >12-hour · 2:30 PM</option
                    >
                  </select>
                </label>
              </div>
            </fieldset>
          </section>
        </div>
        <div class="settings-save-bar save-bar" bind:clientHeight={saveBarHeight}>
          <div class="save-status save-bar-status" aria-live="polite">
            <span class:changed={dirty} class="save-status-dot"></span>{saving
              ? 'Saving…'
              : dirty
                ? 'Unsaved'
                : status}
          </div>
          {#if error}<div class="save-error save-bar-feedback" role="alert">
              <span>{error}</span>
              {#if conflicted}<button
                  type="button"
                  aria-label="Reload saved settings"
                  disabled={saving || loading}
                  onclick={() => void load()}>Reload</button
                >{/if}
              {#if expired}<a href={signInHref(USER_SETTINGS_PATH)} target="_blank" rel="noopener"
                  >Sign in ↗</a
                >{/if}
            </div>{/if}
          <div class="save-bar-actions action-group">
            <button
              type="button"
              aria-label="Discard changes"
              disabled={!dirty || saving || loading || conflicted}
              onclick={discard}>Discard</button
            >
            <button
              class="primary"
              type="submit"
              aria-label="Save changes"
              disabled={!dirty || saving || loading || conflicted}
              ><Icon name={saving ? 'spinner' : 'save'} />Save</button
            >
          </div>
        </div>
      </form>
    {/if}
  </div>
</AppShell>

<style>
  .settings-page,
  form,
  .settings-content {
    display: grid;
    gap: var(--layout-gap);
    min-width: 0;
  }
  .settings-page {
    padding-bottom: 12px;
  }
  .settings-heading {
    display: flex;
    align-items: center;
    gap: 20px;
  }
  .back-link {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    min-height: var(--control-height);
    font-size: 0.8rem;
    color: var(--mod-muted);
  }
  .hint {
    color: var(--mod-muted);
    font-size: 0.75rem;
    font-weight: 400;
  }
  .settings-content {
    grid-template-columns: minmax(0, 1.1fr) minmax(0, 1fr);
    align-items: start;
  }
  .settings-section {
    display: grid;
    gap: 12px;
    min-width: 0;
    padding: var(--panel-padding);
    scroll-margin-top: 16px;
  }
  .flush-section {
    gap: 0;
  }
  .flush-section fieldset {
    margin: 0 calc(-1 * var(--panel-padding)) calc(-1 * var(--panel-padding));
  }
  .pin-display-toggle[aria-pressed='true'] {
    background: var(--mod-accent-wash);
    color: var(--mod-accent-text-strong);
  }
  .regional-section {
    grid-column: 1 / -1;
  }
  .settings-section :global(input),
  .settings-section button,
  .settings-section select {
    scroll-margin-block: calc(var(--save-bar-height) + 16px);
  }
  fieldset {
    display: grid;
    gap: 12px;
    border: 0;
    margin: 0;
    padding: 0;
    min-width: 0;
  }
  .appearance-controls {
    gap: 1px;
    background: var(--mod-border);
  }
  .colour-grid {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 1px;
  }
  .colour-grid::after {
    content: '';
    background: var(--mod-card);
  }
  .colour-field {
    display: grid;
    grid-template-columns: minmax(0, 1fr) 160px;
    align-items: stretch;
    min-width: 0;
    background: var(--mod-card);
  }
  .colour-field label {
    display: flex;
    align-items: center;
    padding: 6px 8px;
    color: var(--mod-text);
    font-weight: 500;
  }
  .selection-row {
    position: relative;
    display: flex;
    align-items: center;
    gap: 8px;
    min-height: var(--control-height);
    padding: 6px 8px;
    color: var(--mod-text);
    background: var(--mod-card);
    font-size: 0.75rem;
    font-weight: 500;
    line-height: 1.35;
    cursor: pointer;
  }
  .action-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(min(100%, 150px), 1fr));
    gap: 0;
  }
  .action-choice {
    box-shadow: inset -1px -1px var(--mod-border);
  }
  .selection-row:has(input:enabled):hover {
    background: var(--mod-card-2);
  }
  .selection-row:has(input:checked) {
    background: var(--mod-accent-wash);
    font-weight: 700;
  }
  .selection-row:has(input:focus-visible) {
    outline: 2px solid var(--mod-accent);
    outline-offset: -2px;
  }
  .selection-row:has(input:disabled) {
    cursor: default;
    opacity: 0.65;
  }
  .regional-grid {
    display: grid;
    grid-template-columns: minmax(0, 1fr) minmax(0, 1.3fr) minmax(0, 1fr);
    gap: 1px;
    background: var(--mod-border);
  }
  .regional-field {
    display: grid;
    align-content: start;
    min-width: 0;
    gap: 0;
    color: var(--mod-muted);
    background: var(--mod-card);
    font-size: 0.75rem;
    font-weight: 600;
  }
  .regional-label {
    padding: 8px 12px 0;
  }
  .timezone-heading {
    display: flex;
    align-items: baseline;
    flex-wrap: wrap;
    column-gap: 8px;
  }
  .timezone-heading .hint {
    margin-inline-start: auto;
    text-align: right;
  }
  .regional-field :global(input),
  .regional-field select {
    padding: 4px 12px 8px;
    border: 0;
    background: transparent;
  }
  .regional-field option {
    color: var(--mod-text);
    background: var(--mod-card);
  }
  .regional-field:has(:global(input:enabled), select:enabled):hover,
  .regional-field:focus-within {
    background: var(--mod-card-2);
  }
  .regional-field:has(:global(:focus-visible)) {
    outline: 2px solid var(--mod-accent);
    outline-offset: -2px;
  }
  .regional-field :global(input:focus-visible),
  .regional-field select:focus-visible {
    outline: none;
  }
  .save-status {
    font-size: 0.75rem;
    color: var(--mod-muted);
  }
  .save-status-dot {
    width: 6px;
    height: 6px;
    background: var(--mod-muted);
    flex-shrink: 0;
  }
  .save-status-dot.changed {
    background: var(--mod-accent);
  }
  .save-error {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 8px;
    max-height: 25dvh;
    overflow-y: auto;
    color: var(--mod-negative-text);
    font-size: 0.8rem;
  }
  .save-error a {
    text-decoration: underline;
  }
  .load-error {
    display: grid;
    justify-items: start;
    gap: 12px;
  }
  @media (max-width: 960px) {
    .settings-content {
      grid-template-columns: minmax(0, 1fr);
    }
  }
  @media (max-width: 600px) {
    .regional-grid,
    .colour-grid {
      grid-template-columns: minmax(0, 1fr);
    }
    .colour-grid::after {
      display: none;
    }
  }
  @media (max-width: 480px) {
    .settings-section {
      --panel-padding: 12px;
    }
    .action-grid {
      grid-template-columns: repeat(2, minmax(0, 1fr));
    }
  }
</style>
