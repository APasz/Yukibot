<script lang="ts">
  import SelectionLabel from '../../SelectionLabel.svelte';
  import { policies, policy, setPolicy, type PackConfig } from './catalogue';

  let {
    config,
    label = 'Client pack',
    canChangeInclusion,
    update,
  }: {
    config: PackConfig;
    label?: string;
    canChangeInclusion: boolean;
    update: (next: PackConfig) => void;
  } = $props();
</script>

<div class="policy">
  <label
    >{label}
    <select
      disabled={!canChangeInclusion && !config.included_in_client}
      bind:value={() => policy(config), (value) => update(setPolicy(value))}
    >
      {#each Object.entries(policies) as [key, name]}
        <option disabled={!canChangeInclusion && key === 'excluded'} value={key}>{name}</option>
      {/each}
    </select>
  </label>
  {#if config.included_in_client && config.policy === 'optional'}
    <label class="selection-row">
      <input
        type="checkbox"
        checked={config.default_selected}
        onchange={(event) => update({ ...config, default_selected: event.currentTarget.checked })}
      />
      <SelectionLabel text="Selected by default" />
    </label>
  {:else if config.included_in_client && config.policy === 'alternative'}
    <label
      >Choice group<input
        required
        pattern="\S+"
        value={config.choice_group ?? ''}
        oninput={(event) => update({ ...config, choice_group: event.currentTarget.value })}
      /></label
    >
    <label class="selection-row">
      <input
        type="checkbox"
        checked={config.default_choice}
        onchange={(event) => update({ ...config, default_choice: event.currentTarget.checked })}
      />
      <SelectionLabel text="Default choice" />
    </label>
  {/if}
</div>

<style>
  .policy {
    display: flex;
    flex-wrap: wrap;
    align-items: end;
    gap: 1px;
    background: var(--mod-border);
  }
  label {
    flex: 1 1 130px;
    min-width: 0;
    padding: 8px 12px;
    background: var(--mod-card);
  }
  .selection-row {
    align-self: stretch;
  }
</style>
