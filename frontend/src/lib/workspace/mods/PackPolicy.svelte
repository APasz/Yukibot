<script lang="ts">
  import EdgeLatch from '../../EdgeLatch.svelte';
  import { choiceGroupPattern, policies, policy, setPolicy, type PackConfig } from './catalogue';

  let {
    config,
    label = 'Client pack',
    canChangeInclusion,
    groupDefaults = false,
    update,
  }: {
    config: PackConfig;
    label?: string;
    canChangeInclusion: boolean;
    groupDefaults?: boolean;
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
    <EdgeLatch
      label="Selected by default"
      bind:checked={
        () => config.default_selected, (default_selected) => update({ ...config, default_selected })
      }
    />
  {:else if config.included_in_client && config.policy === 'alternative'}
    <label
      >Choice group<input
        required
        pattern={choiceGroupPattern.source}
        value={config.choice_group ?? ''}
        oninput={(event) => update({ ...config, choice_group: event.currentTarget.value })}
      /></label
    >
    {#if !groupDefaults}<EdgeLatch
        label="Default choice"
        bind:checked={
          () => config.default_choice, (default_choice) => update({ ...config, default_choice })
        }
      />{/if}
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
  .policy > :global(label) {
    flex: 1 1 130px;
    min-width: 0;
  }
  label {
    padding: 8px 12px;
    background: var(--mod-card);
  }
  .policy > :global(.latch) {
    align-self: stretch;
  }
</style>
