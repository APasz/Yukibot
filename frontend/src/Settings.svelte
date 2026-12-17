<script lang="ts">
  import { onMount } from 'svelte';
  import AppShell from './lib/AppShell.svelte';
  import Icon from './lib/Icon.svelte';
  import { api, ApiError, errorMessage, requireData, sessionExpired } from './lib/api';
  import { redirectToSignIn, signInHref } from './lib/signin';
  import {
    USER_SETTINGS_PATH,
    effectiveColor,
    resetSettingsSection,
    settingsEqual,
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
  let timezoneOptions = $state.raw<UserSettingsTimezoneOption[]>([]);
  let timezoneError = $state(false);
  let timezoneController: AbortController | null = null;
  const expiredSessionMessage = 'Sign in in another tab to save. Your draft is kept.';
  const dirty = $derived(
    configuration !== null && draft !== null && !settingsEqual(draft, configuration.profile.values),
  );
  const selectedActions = $derived(
    configuration?.actions.filter((option) =>
      draft?.user_plate.visible_actions.includes(option.value),
    ) ?? [],
  );
  const sections: ReadonlyArray<{ id: SettingsSection; label: string }> = [
    { id: 'appearance', label: 'Appearance' },
    { id: 'user-plate', label: 'Pins' },
    { id: 'regional', label: 'Regional' },
  ];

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
        timezoneOptions = options;
        timezoneError = false;
      }
    } catch {
      if (!controller.signal.aborted) timezoneError = true;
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
    error = null;
    expired = false;
    status = 'Discarded';
  }

  function reset(section: SettingsSection): void {
    if (!configuration || !draft || saving) return;
    draft = resetSettingsSection($state.snapshot(draft), configuration.defaults, section);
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
      <div>
        <h1>Settings</h1>
        <p class="hint">Your account · all devices</p>
      </div>
    </header>
    {#if !configuration}
      {#if loading}<p role="status">Loading…</p>
      {:else}<div class="panel load-error">
          <p role="alert">{error}</p>
          <button onclick={() => void load()}><Icon name="refresh" />Retry</button>
        </div>{/if}
    {:else if draft}
      <form onsubmit={save} aria-busy={saving || loading}>
        <nav class="settings-nav" aria-label="Settings sections">
          {#each sections as section}<a href={`#${section.id}`}>{section.label}</a>{/each}
        </nav>
        <div class="settings-content">
          <section
            class="panel settings-section"
            id="appearance"
            aria-labelledby="appearance-heading"
          >
            <div class="section-heading">
              <h2 id="appearance-heading">Appearance</h2>
              <button
                type="button"
                aria-label="Reset appearance"
                disabled={saving || loading}
                onclick={() => reset('appearance')}>Reset</button
              >
            </div>
            <fieldset disabled={saving || loading}>
              <legend class="sr-only">Appearance preferences</legend>
              <div class="colour-grid">
                {#each configuration.colors as option}
                  <div class="colour-field">
                    <label for={`settings-${option.key}`}
                      >{option.label.replace(' colour', '')}</label
                    >
                    <div class="colour-control">
                      <input
                        type="color"
                        id={`settings-${option.key}`}
                        aria-label={option.label}
                        value={effectiveColor(draft, option)}
                        oninput={(event) => {
                          if (draft)
                            draft.appearance[option.key] = event.currentTarget.value.toUpperCase();
                        }}
                      />
                      <output for={`settings-${option.key}`}>{effectiveColor(draft, option)}</output
                      >
                      <button
                        type="button"
                        class="default-colour"
                        aria-label={`Use default ${option.label}`}
                        title="Use default"
                        disabled={draft.appearance[option.key] === null}
                        onclick={() => {
                          if (draft) draft.appearance[option.key] = null;
                        }}><Icon name="refresh" /></button
                      >
                    </div>
                  </div>
                {/each}
              </div>
              <label class="checkbox-row">
                <input
                  type="checkbox"
                  bind:checked={draft.appearance.tooltip_above_on_touch_device}
                />
                <span>Touch tooltips above controls</span>
              </label>
            </fieldset>
            <div class="appearance-preview" aria-label="Appearance preview">
              <span class="eyebrow">Preview</span>
              <div class="preview-samples">
                {#each configuration.colors as option}
                  <div class="preview-sample" style:--sample-colour={effectiveColor(draft, option)}>
                    <span>{option.label.replace(' colour', '')}</span>
                    <Icon
                      name={option.key === 'negative_color_hex' ||
                      option.key === 'warning_color_hex'
                        ? 'alert'
                        : 'check'}
                    />
                  </div>
                {/each}
              </div>
            </div>
          </section>

          <section class="panel settings-section" id="user-plate" aria-labelledby="plate-heading">
            <div class="section-heading">
              <h2 id="plate-heading">Pinned actions</h2>
              <button
                type="button"
                aria-label="Reset pinned actions"
                disabled={saving || loading}
                onclick={() => reset('user-plate')}>Reset</button
              >
            </div>
            <p class="hint">Beside your profile, when permitted. All stay in Utilities.</p>
            <fieldset disabled={saving || loading}>
              <legend class="sr-only">Pinned actions</legend>
              <div class="action-grid">
                {#each configuration.actions as option}
                  <label class="checkbox-row action-choice">
                    <input
                      type="checkbox"
                      value={option.value}
                      bind:group={draft.user_plate.visible_actions}
                    />
                    <span>{option.label}</span>
                  </label>
                {/each}
              </div>
            </fieldset>
            <div class="plate-preview" aria-label="User plate preview">
              <div class="preview-heading">
                <span class="eyebrow">Preview</span><span class="hint"
                  >{selectedActions.length} pinned</span
                >
              </div>
              <div class="plate-preview-content">
                <strong>{configuration.identity.display_name}</strong>
                <div class="plate-preview-actions">
                  {#each selectedActions as option}<span>{option.label}</span>{/each}
                </div>
              </div>
            </div>
          </section>

          <section
            class="panel settings-section regional-section"
            id="regional"
            aria-labelledby="regional-heading"
          >
            <div class="section-heading">
              <h2 id="regional-heading">Regional</h2>
              <button
                type="button"
                aria-label="Reset regional"
                disabled={saving || loading}
                onclick={() => reset('regional')}>Reset</button
              >
            </div>
            <fieldset disabled={saving || loading}>
              <legend class="sr-only">Regional preferences</legend>
              <div class="regional-grid">
                <label>
                  <span id="settings-country-label">Country</span>
                  <select aria-labelledby="settings-country-label" bind:value={draft.country}>
                    <option value={null}>Not set</option>
                    {#each configuration.countries as country}<option value={country.value}
                        >{country.label}</option
                      >{/each}
                  </select>
                </label>
                <label>
                  <span id="settings-timezone-label">Timezone</span>
                  <input
                    aria-labelledby="settings-timezone-label"
                    type="text"
                    list="settings-timezones"
                    bind:value={draft.timestamp.timezone_name}
                    placeholder="UTC"
                    maxlength="128"
                    aria-describedby="timezone-hint"
                    autocomplete="off"
                    spellcheck="false"
                  />
                  <datalist id="settings-timezones">
                    {#each timezoneOptions as option}<option value={option.value}>
                        {option.timezone_code} · {option.offset_text}{option.location_text
                          ? ` · ${option.location_text}`
                          : ''}
                      </option>{/each}
                  </datalist>
                  <span class="hint" id="timezone-hint"
                    >{timezoneError
                      ? 'Suggestions unavailable. Enter a timezone.'
                      : 'City, abbreviation or UTC offset.'}</span
                  >
                </label>
                <label>
                  <span id="settings-time-format-label">Time format</span>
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
        <div class="settings-save-bar" bind:clientHeight={saveBarHeight}>
          <div class="save-status" aria-live="polite">
            <span class:changed={dirty} class="save-status-dot"></span>{saving
              ? 'Saving…'
              : dirty
                ? 'Unsaved'
                : status}
          </div>
          {#if error}<div class="save-error" role="alert">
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
          <div class="save-actions">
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
  .settings-heading p {
    margin-top: 4px;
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
  .settings-nav {
    display: flex;
    flex-wrap: wrap;
    gap: 4px;
    border-bottom: 1px solid var(--mod-border);
  }
  .settings-nav a {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    min-height: var(--control-height);
    padding: 8px 12px;
    border-bottom: 2px solid transparent;
    font-size: 0.8rem;
    font-weight: 650;
  }
  .settings-nav a:hover,
  .settings-nav a:focus-visible {
    border-color: var(--mod-accent);
    background: var(--mod-accent-wash);
  }
  .settings-content {
    grid-template-columns: minmax(0, 1.1fr) minmax(0, 1fr);
    align-items: start;
  }
  .settings-section {
    display: grid;
    gap: 12px;
    min-width: 0;
    padding: 16px;
    scroll-margin-top: 16px;
  }
  .regional-section {
    grid-column: 1 / -1;
  }
  .settings-section :global(input),
  .settings-section button,
  .settings-section select {
    scroll-margin-block: calc(var(--save-bar-height) + 16px);
  }
  .section-heading {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    margin-bottom: 0;
  }
  fieldset {
    display: grid;
    gap: 12px;
    border: 0;
    margin: 0;
    padding: 0;
    min-width: 0;
  }
  .colour-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(min(100%, 250px), 1fr));
    gap: 8px 12px;
  }
  .colour-field {
    display: grid;
    grid-template-columns: minmax(0, 1fr) 160px;
    align-items: center;
    gap: 8px;
  }
  .colour-field label {
    color: var(--mod-text);
  }
  .colour-control {
    display: grid;
    grid-template-columns: 40px minmax(0, 1fr) 40px;
    align-items: center;
    gap: 4px;
    border: 1px solid var(--mod-border-hot);
    background: var(--mod-bg);
  }
  input[type='color'] {
    width: 40px;
    height: 40px;
    min-height: 40px;
    padding: 4px;
    border: 0;
    cursor: pointer;
  }
  output {
    font-size: 0.75rem;
    font-variant-numeric: tabular-nums;
  }
  .default-colour {
    width: 40px;
    padding: 0;
    border: 0;
    border-left: 1px solid var(--mod-border);
    background: transparent;
    color: var(--mod-muted);
  }
  .default-colour :global(.icon) {
    width: 14px;
    height: 14px;
  }
  .checkbox-row {
    display: flex;
    align-items: center;
    gap: 8px;
    min-height: var(--control-height);
    color: var(--mod-text);
    font-size: 0.75rem;
    font-weight: 500;
    cursor: pointer;
  }
  .appearance-preview,
  .plate-preview {
    display: grid;
    gap: 10px;
    padding-top: 12px;
    border-top: 1px solid var(--mod-border);
  }
  .appearance-preview {
    grid-template-columns: auto minmax(0, 1fr);
    align-items: center;
  }
  .preview-heading {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
  }
  .preview-samples {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
  }
  .preview-sample {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 6px 8px;
    color: var(--sample-colour);
    border: 1px solid color-mix(in srgb, var(--sample-colour) 60%, transparent);
    background: color-mix(in srgb, var(--sample-colour) 10%, var(--mod-bg));
    font-size: 0.75rem;
  }
  .preview-sample :global(.icon) {
    width: 12px;
    height: 12px;
  }
  .action-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(min(100%, 150px), 1fr));
    gap: 6px;
  }
  .action-choice {
    padding: 6px 8px;
    border: 1px solid var(--mod-border);
    line-height: 1.35;
  }
  .action-choice:has(input:checked) {
    border-color: var(--mod-accent-border);
    background: var(--mod-accent-wash);
  }
  .plate-preview-content,
  .plate-preview-actions {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 6px;
  }
  .plate-preview-content {
    gap: 12px;
    font-size: 0.8rem;
  }
  .plate-preview-actions span {
    padding: 4px 6px;
    border: 1px solid var(--mod-border-hot);
    font-size: 0.7rem;
  }
  .regional-grid {
    display: grid;
    grid-template-columns: 1fr 1.3fr 1fr;
    align-items: start;
    gap: 12px;
  }
  .settings-save-bar {
    position: sticky;
    bottom: calc(8px + env(safe-area-inset-bottom, 0px));
    z-index: 4;
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 8px 12px;
    padding: 10px 12px;
    border: 1px solid var(--mod-border-hot);
    background: var(--mod-card);
    box-shadow: 0 8px 28px #0009;
  }
  .save-status {
    display: flex;
    gap: 8px;
    align-items: center;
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
  .save-actions {
    display: flex;
    gap: 8px;
    margin-left: auto;
  }
  .save-error {
    order: 3;
    flex-basis: 100%;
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
    .regional-grid {
      grid-template-columns: minmax(0, 1fr);
    }
  }
  @media (max-width: 480px) {
    .settings-section {
      padding: 12px;
    }
    .settings-nav a {
      flex: 1;
      padding-inline: 6px;
      font-size: 0.75rem;
    }
    .action-grid {
      grid-template-columns: repeat(2, minmax(0, 1fr));
    }
  }
</style>
