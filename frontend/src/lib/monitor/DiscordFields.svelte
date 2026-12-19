<script lang="ts">
  import Icon, { type IconName } from '../Icon.svelte';
  import SelectionLabel from '../SelectionLabel.svelte';
  import type { Schema } from './model';

  type Field = Schema['DiscordActivityField'];
  let {
    edit,
    onchange,
    choices,
    limit,
  }: {
    edit: Schema['DiscordEdit'];
    onchange: (fields: Field[]) => void;
    choices: Record<string, string>;
    limit: number;
  } = $props();

  const id = $props.id();
  const descriptions: Record<Field, { icon: IconName; example: string; subtitle: string }> = {
    ram: { icon: 'ram', example: '54(2)', subtitle: 'System (Swap)' },
    cpu: { icon: 'cpu', example: '36!', subtitle: 'Average Utilisation ! = Hot Core' },
    players: { icon: 'players', example: '7/20', subtitle: 'Count / Total' },
    app: { icon: 'gamepad', example: 'Minecraft', subtitle: 'Instance Name' },
    disk_alert: { icon: 'disk', example: 'Data @ 92', subtitle: 'Disk Name @ Percentage Full' },
  };
  const options = $derived(Object.keys(choices) as Field[]);
  const fields = $derived(edit.fields);
  const ordered = $derived([...fields, ...options.filter((field) => !fields.includes(field))]);
  const preview = $derived(
    Array.from(
      fields.length
        ? edit.prefix +
            fields.map((field) => descriptions[field].example).join(edit.separator) +
            edit.suffix
        : edit.fallback_text.trim(),
    ),
  );

  function move(field: Field, step: -1 | 1) {
    const next = fields.filter((item) => item !== field);
    next.splice(fields.indexOf(field) + step, 0, field);
    onchange(next);
  }
</script>

<div class="preview">
  <span class="field-label">Activity preview · {fields.length ? 'Sample values' : 'Fallback'}</span>
  <output aria-label="Activity preview">{preview.slice(0, limit).join('') || '—'}</output>
  {#if preview.length > limit}
    <span class="notice warning">Sample truncated to {limit} characters.</span>
  {/if}
</div>
<fieldset>
  <legend class="sr-only">Activity fields in display order</legend>
  {#each ordered as field, index (field)}
    {@const selected = index < fields.length}
    {@const label = choices[field]!}
    {@const description = descriptions[field]}
    {@const hint = id + '-' + field}
    <div class="option">
      <label class="selection-row">
        <input
          class="sr-only"
          type="checkbox"
          aria-label={label}
          aria-describedby={hint}
          checked={selected}
          onchange={() =>
            onchange(selected ? fields.filter((item) => item !== field) : [...fields, field])}
        />
        <Icon name={description.icon} />
        <SelectionLabel text={label}>
          <small id={hint}>
            {description.subtitle}
            {#if field === 'app'}
              <span class="sr-only">alternates with</span>
              <Icon name="repeat" /> Session Name
            {/if}
          </small>
        </SelectionLabel>
      </label>
      {#if selected}
        <div class="action-group">
          <button
            type="button"
            aria-label={'Move ' + label + ' up'}
            disabled={index === 0}
            onclick={() => move(field, -1)}><Icon name="chevrons-up" /></button
          >
          <button
            type="button"
            aria-label={'Move ' + label + ' down'}
            disabled={index === fields.length - 1}
            onclick={() => move(field, 1)}><Icon name="chevrons-down" /></button
          >
        </div>
      {/if}
    </div>
  {/each}
</fieldset>

<style>
  .preview {
    display: grid;
    gap: 4px;
    padding: 10px 14px;
    grid-column: 1 / -1;
    background: var(--mod-card-2);
  }
  @media (max-width: 759px) and (min-height: 480px) {
    :global(.monitor:not(:has(.connection-notice))) .preview {
      position: sticky;
      top: 0;
      z-index: 1;
    }
  }
  output {
    font-size: 0.9rem;
    white-space: pre-wrap;
    font-weight: 600;
  }
  fieldset {
    display: grid;
    grid-auto-rows: 1fr;
    gap: 1px;
  }
  .option {
    display: flex;
    background: var(--mod-card);
  }
  .selection-row {
    flex: 1;
    min-width: 0;
  }
  small {
    display: block;
    text-wrap: balance;
    margin-top: 2px;
    font-size: 0.72rem;
    font-weight: 400;
    color: var(--mod-muted);
  }
  small :global(.icon) {
    width: 1.1em;
    height: 1.1em;
    vertical-align: middle;
  }
  .action-group {
    border: 0;
    border-inline-start: 1px solid var(--mod-border);
  }
  .action-group button {
    min-width: var(--control-height);
  }
</style>
