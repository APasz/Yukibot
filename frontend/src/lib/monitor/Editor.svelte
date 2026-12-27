<script lang="ts">
  import ErrorToast from '../notifications/ErrorToast.svelte';
  import { api, type ValidationIssue } from '../api';
  import { resource } from '../resource.svelte';
  import { tooltipText } from '../tooltips';
  import {
    metrics,
    path,
    result,
    serializeDraft,
    type Config,
    type Section,
    type Schema,
    type Draft,
  } from './model';
  import EditStatus from './EditStatus.svelte';
  import Field from './Field.svelte';
  import { fieldErrors } from './validation.svelte';
  import Icon from '../Icon.svelte';
  import AppIcon from '../AppIcon.svelte';
  import SelectionLabel from '../SelectionLabel.svelte';
  import DiscordFields from './DiscordFields.svelte';
  import { untrack } from 'svelte';

  let { config, section, online }: { config: Config; section: Section; online: boolean } = $props();
  const errors = fieldErrors();
  const levels = ['warning', 'critical'] as const;
  const resources = ['cpu', 'ram'] as const;
  const kinds = ['total', 'reserved'] as const;
  const mounts = ['primary', 'secondary'] as const;
  const textFields = [
    { name: 'prefix', label: 'Prefix', max: 40 },
    { name: 'separator', label: 'Separator', max: 16 },
    { name: 'suffix', label: 'Suffix', max: 40 },
    { name: 'fallback_text', label: 'Fallback text', max: 80 },
  ] as const;
  const numberFields = [
    { name: 'refresh_interval_seconds', label: 'Refresh interval (seconds)', min: 1, max: 60 },
    { name: 'units_per_app', label: 'Units per app', min: 1, max: 20 },
    { name: 'alt_text_percentage', label: 'Alternate text (%)', min: 0, max: 100 },
  ] as const;
  const titles: Record<Section, string> = {
    thresholds: 'Usage thresholds',
    capacity: 'Resource capacity',
    fonts: 'Title fonts',
    installs: 'App installs',
    disks: 'Disks',
    discord: 'Discord activity',
  };
  let saved = $state.raw<Schema['MonitorEditor'] | null>(null);
  let draft = $state<Draft | null>(null);
  let saving = $state(false);
  let justSaved = $state(false);
  let error = $state('');
  const choices = $derived(saved?.choices ?? {});
  const baseline = $derived(saved && serializeDraft(saved.draft));
  const dirty = $derived(draft !== null && serializeDraft(draft) !== baseline);
  const editor = resource(
    untrack(() => titles[section]),
    () => online && !untrack(() => dirty),
    async (signal) =>
      result(
        await api.GET('/api/monitor/{node_name}/settings/{section}', {
          params: { path: { node_name: config.name, section } },
          signal,
        }),
      ),
  );
  $effect(() => {
    const data = editor.data;
    if (data && !untrack(() => dirty)) apply(data);
  });
  function apply(value: Schema['MonitorEditor']) {
    errors.clear();
    saved = value;
    draft = structuredClone(value.draft);
    error = '';
    justSaved = false;
  }
  function fieldName({ path }: ValidationIssue) {
    const key = path.at(-1);
    if (draft?.section === 'thresholds' && saved?.draft.section === 'thresholds') {
      const metric = metrics.find(({ name }) => path.includes(name))?.name;
      if (!metric) return;
      const changed = draft.values[metric].warning !== saved.draft.values[metric].warning;
      const level = levels.find((level) => level === key) ?? (changed ? 'warning' : 'critical');
      return metric + '.' + level;
    }
    if (section === 'fonts') return 'urls';
    if (section === 'discord' && key === 'activity') return 'fallback_text';
    return typeof key === 'string' ? key : undefined;
  }
  async function save(event: SubmitEvent & { currentTarget: HTMLFormElement }) {
    event.preventDefault();
    if (!online || saving || !dirty || !draft) return;
    const form = event.currentTarget;
    error = '';
    justSaved = false;
    if (!errors.validate(form)) return;
    saving = true;
    try {
      apply(
        result(
          await api.PUT('/api/monitor/{node_name}/settings', {
            params: path(config.name),
            body: $state.snapshot(draft),
          }),
        ),
      );
      justSaved = true;
    } catch (cause) {
      error = errors.report(form, cause, fieldName);
    } finally {
      saving = false;
    }
  }
</script>

<svelte:window
  onbeforeunload={(event) => {
    if (dirty) event.preventDefault();
  }}
/>
<form class="panel editor" novalidate onsubmit={save}>
  <div class="panel-heading">
    <h2>{titles[section]}</h2>
    <EditStatus
      {dirty}
      {saving}
      loading={editor.loading}
      message={editor.failed && !draft ? 'Unavailable' : justSaved ? 'Saved' : ''}
    />
    <div class="action-group panel-actions">
      <button type="button" disabled={!dirty || saving} onclick={() => saved && apply(saved)}
        ><Icon name="undo" />Discard</button
      >
      <button class="primary" disabled={!dirty || saving || !online || editor.loading}
        ><Icon name="save" />Save</button
      >
    </div>
  </div>
  {#if error}<ErrorToast title="Monitoring" message={error} />{/if}
  {#if draft && saved}
    {@const edit = draft}
    <fieldset disabled={!online || saving || editor.loading}>
      <legend class="sr-only">{titles[section]}</legend>
      {#if edit.section === 'thresholds'}
        <div class="field-grid thresholds">
          {#each metrics as metric}
            {#each levels as level, index}
              {@const prefix = metric.name + '.'}
              <Field
                label={metric.label + ' ' + level + ' (%)'}
                {...errors.field(prefix + level, prefix + levels[1 - index])}
              >
                {#snippet children(control)}
                  <input
                    {...control}
                    type="number"
                    min="0"
                    max="100"
                    required
                    bind:value={edit.values[metric.name][level]}
                  />
                {/snippet}
              </Field>
            {/each}
          {/each}
        </div>
      {:else if edit.section === 'capacity'}
        <div class="field-grid">
          {#each resources as key}
            {#each kinds as kind}
              {@const name = `${key}_points_${kind}` as const}
              <Field
                label={key.toUpperCase() + ' points ' + kind}
                {...errors.field(name, key + '_points_reserved')}
              >
                {#snippet children(control)}
                  <input
                    {...control}
                    type="number"
                    min="0"
                    max={kind === 'reserved' ? edit[`${key}_points_total`] : undefined}
                    required
                    bind:value={edit[name]}
                  />
                {/snippet}
              </Field>
            {/each}
          {/each}
        </div>
      {:else if edit.section === 'fonts'}
        <Field label="Google Fonts specimen or CSS URLs · one per line" {...errors.field('urls')}>
          {#snippet children(control)}
            <textarea {...control} rows="5" bind:value={edit.urls}></textarea>
          {/snippet}
        </Field>
      {:else if edit.section === 'installs'}
        {@const scopes = errors.field('scopes')}
        <fieldset
          name={scopes.name}
          data-invalid={!!scopes.error}
          aria-describedby={scopes.error ? 'scope-error' : undefined}
          oninput={scopes.oninput}
        >
          <legend class="sr-only">Allowed apps</legend>
          <label class="selection-row">
            <input type="checkbox" bind:checked={edit.enabled} />
            <Icon name="package" />
            <SelectionLabel text="Enable app installs" />
          </label>
          {#if scopes.error}<div class="field-error" id="scope-error" role="alert">
              {tooltipText(scopes.error)}
            </div>{/if}
          <div class="field-grid">
            {#each Object.entries(choices) as [scope, label]}
              <label class="selection-row">
                <input
                  type="checkbox"
                  aria-invalid={!!scopes.error}
                  disabled={!edit.enabled}
                  value={scope}
                  bind:group={edit.scopes}
                />
                <AppIcon {scope} size="small" />
                <SelectionLabel text={label} />
              </label>
            {/each}
          </div>
        </fieldset>
      {:else if edit.section === 'disks'}
        <div class="field-grid">
          {#each mounts as key}
            <Field
              label={key === 'primary' ? 'Primary disk' : 'Secondary disk'}
              {...errors.field(key)}
            >
              {#snippet children(control)}
                <select {...control} bind:value={edit[key]}>
                  <option value={null}>{key === 'primary' ? 'Default' : 'None'}</option>
                  {#each Object.entries(choices) as [mount, label]}
                    <option value={mount}>{mount} · {label}</option>
                  {/each}
                </select>
              {/snippet}
            </Field>
          {/each}
          {#each edit.disks as disk}
            <label class="field-cell"
              ><span class="field-label">Label · {disk.mount}</span>
              <input bind:value={disk.label} placeholder={choices[disk.mount]} /></label
            >
            <label class="selection-row">
              <input type="checkbox" bind:checked={disk.activity} />
              <Icon name="disk" />
              <SelectionLabel text={'Show ' + disk.mount + ' in activity'} />
            </label>
          {:else}<span class="row">No manageable disks.</span>{/each}
        </div>
      {:else if edit.section === 'discord'}
        <div class="activity-editor">
          <DiscordFields
            {edit}
            onchange={(fields) => {
              errors.clearField('fallback_text');
              edit.fields = fields;
            }}
            {choices}
            limit={config.activity_text_limit}
          />
          <div class="activity-settings">
            <div class="field-grid">
              {#each textFields as { name, label, max }}
                <Field {label} {...errors.field(name)}>
                  {#snippet children(control)}
                    <input
                      {...control}
                      required={name === 'separator' ||
                        (name === 'fallback_text' && !edit.fields.length)}
                      maxlength={max}
                      bind:value={edit[name]}
                    />
                  {/snippet}
                </Field>
              {/each}
            </div>
            <div class="field-grid rotation">
              {#each numberFields as { name, label, min, max }}
                {@const restricted = name === 'refresh_interval_seconds' && !config.root}
                <Field label={restricted ? label + ' · Root only' : label} {...errors.field(name)}>
                  {#snippet children(control)}
                    <input
                      {...control}
                      type="number"
                      {min}
                      {max}
                      required
                      disabled={restricted}
                      bind:value={edit[name]}
                    />
                  {/snippet}
                </Field>
              {/each}
            </div>
          </div>
        </div>
      {/if}
    </fieldset>
  {/if}
</form>

<style>
  @media (min-width: 20rem) {
    .thresholds {
      grid-template-columns: repeat(2, minmax(0, 1fr));
    }
  }
  .activity-editor,
  .activity-settings {
    display: grid;
    gap: 1px;
    background: var(--mod-border);
    min-width: 0;
  }
  @media (min-width: 760px) {
    .activity-editor {
      grid-template-columns: minmax(14rem, 1fr) minmax(0, 2fr);
    }
    .rotation {
      grid-template-columns: repeat(3, minmax(0, 1fr));
    }
  }
</style>
