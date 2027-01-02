<script lang="ts" module>
  import { powerButtonStyles } from './generated/power-buttons';
  import { powerIcon, powerTone, type PowerButtonTarget } from './lib/power-buttons';
  import type { Action } from './lib/workspace/model';
  import './lib/power-button.css';

  const startStop = ['start', 'stop'] as const;
  const powerFields = [
    { target: 'home_start_stop', location: 'Home', actions: startStop },
    { target: 'app_start_stop', location: 'App', actions: startStop },
    { target: 'app_kill', location: 'App', actions: ['kill'] },
  ] satisfies { target: PowerButtonTarget; location: string; actions: readonly Action[] }[];
  const actionLabels: Record<Action, string> = { start: 'Start', stop: 'Stop', kill: 'Kill' };
  const powerOptions = powerButtonStyles.map((value) => ({
    value,
    label: value.charAt(0).toUpperCase() + value.slice(1).replaceAll('_', ' '),
  }));

  function previewPower(button: HTMLButtonElement): void {
    button.dataset.previewing = '';
    const sweeps = button
      .getAnimations({ subtree: true })
      .filter(
        (animation) =>
          animation instanceof CSSAnimation && animation.animationName === 'power-sweep',
      );
    const [first] = sweeps;
    const reset = () => {
      // A finish event can arrive after a click has restarted the same sweep.
      if (first?.playState !== 'running') delete button.dataset.previewing;
    };
    if (!first) return reset();
    for (const sweep of sweeps) sweep.currentTime = 0;
    first.onfinish = first.oncancel = reset;
  }
</script>

<script lang="ts">
  import { dateFormats } from './generated/date-time';
  import { dateFormatter } from './lib/portal-clock';
  import PinnedActions from './lib/PinnedActions.svelte';
  import ChoiceLatch from './lib/ChoiceLatch.svelte';
  import ErrorToast from './lib/notifications/ErrorToast.svelte';
  import { onMount } from 'svelte';
  import AppShell from './lib/AppShell.svelte';
  import ColorPicker from './lib/ColorPicker.svelte';
  import Icon from './lib/Icon.svelte';
  import MaskArt from './lib/MaskArt.svelte';
  import { hiddenValueStyles } from './lib/hidden-glyphs';
  import TimezoneInput from './lib/TimezoneInput.svelte';
  import { api, ApiError, errorMessage, readSignal, sessionExpired } from './lib/api';
  import { saveSettings, settingsData } from './lib/user-settings-api';
  import { provideRecovery } from './lib/notifications';
  import { redirectToSignIn, signInHref } from './lib/signin';
  import {
    effectiveColor,
    pageSizeOptions,
    resetSettingsSection,
    savedConfiguration,
    settingsEqual,
    timeFormatChoice,
    USER_SETTINGS_PATH,
    type SettingsSection,
    type UserSettings,
    type UserSettingsConfiguration,
    type SettingsSaved,
  } from './lib/user-settings';

  const exampleDate = new Date(2027, 0, 3);
  const dateOptions = dateFormats.map((value) => ({
    value,
    label: value === 'browser' ? 'Browser default' : dateFormatter(value)(exampleDate),
  }));

  let configuration = $state.raw<UserSettingsConfiguration | null>(null);
  const loadNotice = provideRecovery(() => configuration?.identity.user_id ?? null).load(
    'Settings',
    load,
  );
  let draft = $state<UserSettings | null>(null);
  let loading = $state(true);
  let saving = $state(false);
  let error = $state<string | null>(null);
  let status = $state('Saved');
  let conflicted = $state(false);
  let expired = $state(false);
  let saveBarHeight = $state(0);
  let actionBar = $state<HTMLDivElement>();
  let appearanceResetRevision = $state(0);
  let maskPreview = $state<ReturnType<typeof MaskArt>>();
  let suggestionsUnavailable = $state(false);
  const expiredSessionMessage = 'Sign in in another tab to save. Your draft is kept.';
  const dirty = $derived(
    configuration !== null && draft !== null && !settingsEqual(draft, configuration.profile.values),
  );

  const settingsSaved: SettingsSaved = (previousRevision, saved) => {
    const { profile, identity } = saved;
    if (!configuration || !draft || identity.user_id !== configuration.identity.user_id) return;
    if (configuration.profile.revision !== previousRevision) {
      // The utility reloaded newer settings. Never rebase unrelated edits onto an unseen revision.
      if (dirty || saving || loading) return;
      configuration = savedConfiguration(configuration, saved);
      draft = structuredClone(profile.values);
      appearanceResetRevision += 1;
      return;
    }
    const { timestamp } = profile.values;
    if (draft.timestamp.timezone_name === configuration.profile.values.timestamp.timezone_name)
      draft.timestamp.timezone_name = timestamp.timezone_name;
    draft.timestamp.style = timestamp.style;
    draft.timestamp.starred = [...timestamp.starred];
    draft.timestamp.rounding_unit = timestamp.rounding_unit;
    configuration = savedConfiguration(configuration, saved);
    draft.pinned_currencies = [...profile.values.pinned_currencies];
    draft.pinned_drink_units = [...profile.values.pinned_drink_units];
    draft.unit_converter = structuredClone(profile.values.unit_converter);
  };

  async function load(): Promise<void> {
    if (saving || (configuration && !conflicted)) return;
    loading = true;
    error = null;
    try {
      configuration = settingsData(
        await api.GET('/api/user-settings/config', { signal: readSignal() }),
      );
      draft = structuredClone(configuration.profile.values);
      loadNotice.clear();
      appearanceResetRevision += 1;
      conflicted = false;
      expired = false;
      status = 'Saved';
    } catch (cause) {
      expired = sessionExpired(cause);
      if (expired && !dirty) redirectToSignIn();
      else if (!configuration) loadNotice.failed(cause);
      else error = expired ? expiredSessionMessage : errorMessage(cause);
    } finally {
      loading = false;
    }
  }

  onMount(() => void load());

  const draftBlock = $derived.by(() => {
    if (saving || loading) return 'Wait for the current action to finish.';
    if (conflicted) return 'Reload the saved settings first.';
    if (!dirty) return 'No changes.';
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
    if (!configuration || !draft || draftBlock) return;
    saving = true;
    error = null;
    expired = false;
    try {
      const result = await saveSettings({
        values: $state.snapshot(draft),
        revision: configuration.profile.revision,
      });
      configuration = savedConfiguration(configuration, result);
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

<AppShell
  {actionBar}
  identity={configuration?.identity ?? null}
  currentPage={USER_SETTINGS_PATH}
  pageTitle="Settings"
  onSettingsSaved={settingsSaved}
>
  <div class="page-stack" style:--save-bar-height={`${saveBarHeight}px`}>
    {#if !configuration}
      <p role="status">{loading ? 'Loading…' : 'Settings unavailable.'}</p>
    {:else if draft}
      {@const buttons = draft.appearance.power_buttons}
      {@const avatarAction = draft.user_plate.avatar_action}
      <form onsubmit={save} aria-busy={saving || loading}>
        <div class="settings-content">
          <section
            class="panel panel-stack flush-panel settings-section"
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
              <label class="colour-field workspace-preference">
                <span id="settings-workspace-label">App header</span>
                <select
                  aria-labelledby="settings-workspace-label"
                  bind:value={draft.appearance.workspace_mode}
                >
                  <option value="auto">Auto · Shrink on scroll</option>
                  <option value="library">Library</option>
                  <option value="compact">Compact</option>
                </select>
              </label>
              <label class="colour-field workspace-preference">
                <span id="settings-page-size-label">App settings page size</span>
                <select
                  aria-labelledby="settings-page-size-label"
                  bind:value={draft.appearance.app_settings_page_size}
                >
                  {#each pageSizeOptions as { size, label }}
                    <option value={size}>{label}</option>
                  {/each}
                </select>
              </label>
              <div class="colour-field workspace-preference preview-preference">
                <label for="settings-hidden-value-style">Hidden value style</label>
                <button
                  type="button"
                  class="mask-preview"
                  aria-label="Preview hidden value style"
                  onclick={() => maskPreview?.preview()}
                >
                  <MaskArt
                    bind:this={maskPreview}
                    glyphStyle={draft.appearance.hidden_value_style}
                  />
                </button>
                <select
                  id="settings-hidden-value-style"
                  bind:value={draft.appearance.hidden_value_style}
                >
                  {#each Object.entries(hiddenValueStyles) as [value, label]}
                    <option {value}>{label}</option>
                  {/each}
                </select>
              </div>
              <div
                data-power-preview
                style:--mod-positive={draft.appearance.positive_color_hex}
                style:--mod-warning={draft.appearance.warning_color_hex}
                style:--mod-negative={draft.appearance.negative_color_hex}
              >
                {#each powerFields as { target, location, actions }}
                  {@const design = buttons[target]}
                  <div class="colour-field workspace-preference preview-preference">
                    <label for={`settings-${target}`}
                      >{location}
                      {actions.map((action) => actionLabels[action]).join('/')} style</label
                    >
                    <span class="power-samples">
                      {#each actions as action}
                        <button
                          type="button"
                          aria-label={`Preview ${location} ${actionLabels[action]} animation`}
                          data-action={action}
                          data-power-style={design}
                          data-power-tone={powerTone(action, target, buttons)}
                          onclick={(event) => previewPower(event.currentTarget)}
                          ><Icon name={powerIcon(action, design)} /></button
                        >
                      {/each}
                    </span>
                    <select id={`settings-${target}`} bind:value={buttons[target]}>
                      {#each powerOptions as option}
                        <option value={option.value}>{option.label}</option>
                      {/each}
                    </select>
                  </div>
                {/each}
                <ChoiceLatch
                  label="Home Stop colour"
                  options={['Warning', 'Error']}
                  keystones={['var(--mod-warning)', 'var(--mod-negative)']}
                  bind:checked={buttons.home_stop_error}
                />
              </div>
              <ChoiceLatch
                label="Touch tooltip position"
                options={['Below', 'Above']}
                bind:checked={draft.appearance.tooltip_above_on_touch_device}
              />
            </fieldset>
          </section>

          <section
            class="panel panel-stack flush-panel settings-section"
            id="user-plate"
            aria-labelledby="plate-heading"
          >
            <div class="section-heading panel-heading">
              <h2 id="plate-heading">Pinned Actions</h2>
              <div class="panel-actions action-group">
                <button
                  type="button"
                  aria-label="Reset pinned actions"
                  disabled={saving || loading}
                  onclick={() => reset('user-plate')}>Reset</button
                >
              </div>
            </div>
            <div class="colour-field workspace-preference avatar-preference">
              <label for="settings-avatar-action"><Icon name="account" />Avatar action</label>
              <select
                id="settings-avatar-action"
                disabled={saving || loading}
                bind:value={draft.user_plate.avatar_action}
              >
                <option value={null}>Tooltip only</option>
                {#if avatarAction && !configuration.avatar_actions.some(({ value }) => value === avatarAction)}
                  <option value={avatarAction} disabled>Unavailable · Tooltip only</option>
                {/if}
                {#each configuration.avatar_actions as option}
                  <option value={option.value}>{option.label}</option>
                {/each}
              </select>
            </div>
            <fieldset disabled={saving || loading}>
              <legend class="sr-only">Pinned actions</legend>
              <PinnedActions
                actions={configuration.actions}
                available={configuration.avatar_actions}
                bind:pins={draft.user_plate.pins}
              />
            </fieldset>
          </section>

          <section
            class="panel panel-stack flush-panel settings-section regional-section"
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
              <div class="field-grid regional-grid">
                <label class="field-cell">
                  <span class="field-label" id="settings-country-label">Country</span>
                  <select aria-labelledby="settings-country-label" bind:value={draft.country}>
                    <option value={null}>Not set</option>
                    {#each configuration.countries as country}<option value={country.value}
                        >{country.label}</option
                      >{/each}
                  </select>
                </label>
                <div class="field-cell">
                  <div class="field-heading">
                    <label id="settings-timezone-label" for="settings-timezone">Timezone</label>
                    <span class="field-note" id="timezone-hint"
                      >{suggestionsUnavailable
                        ? 'Suggestions unavailable. Enter a timezone.'
                        : 'City, abbreviation or UTC offset.'}</span
                    >
                  </div>
                  <TimezoneInput
                    id="settings-timezone"
                    labelledby="settings-timezone-label"
                    describedby="timezone-hint"
                    bind:value={draft.timestamp.timezone_name}
                    bind:unavailable={suggestionsUnavailable}
                    disabled={saving || loading}
                  />
                </div>
                <label class="field-cell">
                  <span class="field-label" id="settings-date-label">Date format</span>
                  <select
                    aria-labelledby="settings-date-label"
                    bind:value={draft.web_chat.date_format}
                  >
                    {#each dateOptions as option}
                      <option value={option.value}>{option.label}</option>
                    {/each}
                  </select>
                </label>
                <ChoiceLatch {...timeFormatChoice} bind:checked={draft.web_chat.use_24_hour_time} />
              </div>
            </fieldset>
          </section>
        </div>
        <div
          class="settings-save-bar save-bar"
          bind:this={actionBar}
          bind:clientHeight={saveBarHeight}
        >
          <div class="save-status save-bar-status" aria-live="polite">
            <span class:changed={dirty} class="save-status-dot"></span>{saving
              ? 'Saving…'
              : dirty
                ? 'Unsaved'
                : status}
          </div>
          {#if error}
            <ErrorToast
              title="Settings"
              message={error}
              retry={conflicted ? load : undefined}
              retryLabel="Reload saved settings"
              busy={saving || loading}
              signIn={expired ? signInHref(USER_SETTINGS_PATH) : undefined}
            />
          {/if}
          <div class="save-bar-actions action-group">
            <button
              type="button"
              aria-label="Discard changes"
              disabled={!!draftBlock}
              data-tooltip={draftBlock}
              onclick={discard}>Discard</button
            >
            <button
              class="primary"
              type="submit"
              aria-label="Save changes"
              disabled={!!draftBlock}
              data-tooltip={draftBlock}><Icon name={saving ? 'spinner' : 'save'} />Save</button
            >
          </div>
        </div>
      </form>
    {/if}
  </div>
</AppShell>

<style>
  form,
  .settings-content {
    display: grid;
    gap: var(--layout-gap);
    min-width: 0;
  }
  .settings-content {
    grid-template-columns: minmax(0, 1.1fr) minmax(0, 1fr);
    align-items: start;
  }
  .settings-section {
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
  .workspace-preference {
    --focus-outline-offset: -2px;
    grid-template-columns: 1fr minmax(0, 190px);
    align-items: center;
    column-gap: 4px;
    padding-left: 8px;
    color: var(--mod-text);
  }
  .workspace-preference select {
    align-self: stretch;
  }
  [data-power-preview] {
    display: contents;
  }
  .preview-preference {
    grid-template-columns: minmax(0, 1fr) auto minmax(0, 190px);
    padding-left: 0;
  }
  .mask-preview {
    width: 156px;
    height: 36px;
    padding: 0;
    background: transparent;
    border: 0;
  }
  .power-samples {
    display: flex;
    gap: 2px;
  }
  .power-samples > button {
    min-height: 0;
    padding: 0;
    width: 48px;
    height: 36px;
  }
  .colour-field label {
    display: flex;
    align-items: center;
    padding: 6px 8px;
    color: var(--mod-text);
    font-weight: 500;
  }
  .avatar-preference {
    grid-template-columns: 1fr clamp(8.25rem, 33%, 190px);
    padding-left: 0;
    border-bottom: 1px solid var(--mod-border);
  }
  .avatar-preference label {
    gap: 8px;
  }
  .avatar-preference :global(.icon) {
    color: var(--mod-muted);
  }
  .regional-grid {
    grid-template-columns: minmax(0, 1fr) minmax(0, 1.4fr) minmax(0, 0.8fr) minmax(0, 1fr);
  }
  .regional-grid > :global(.latch),
  .regional-grid .field-cell {
    grid-row: span 2;
  }
  .regional-grid .field-cell {
    grid-template-rows: subgrid;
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
  @media (max-width: 960px) {
    .regional-grid {
      grid-template-columns: repeat(2, minmax(0, 1fr));
    }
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
    .preview-preference {
      grid-template-columns: 1fr auto;
    }
    .preview-preference select {
      grid-column: 1 / -1;
    }
  }
</style>
