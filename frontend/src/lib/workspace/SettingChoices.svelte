<script lang="ts" module>
  const SEARCHABLE_CHOICE_COUNT = 12;
</script>

<script lang="ts">
  import { tick } from 'svelte';
  import Dialog from '../Dialog.svelte';
  import Icon from '../Icon.svelte';
  import ConsoleSearch from './ConsoleSearch.svelte';
  import { settingPrivacy, type Setting } from './settings';

  let {
    id,
    item,
    text,
    active,
    disabled,
    errorId,
    update,
  }: {
    id?: string;
    item: Setting;
    text: string;
    active: boolean;
    disabled: boolean;
    errorId?: string;
    update: (raw: string) => void;
  } = $props();

  const label = $derived(item.allows_text_input ? item.label + ' presets' : item.label);
  const prompt = $derived(
    item.allows_text_input ? 'Presets' : (settingPrivacy(item) ?? (text || 'Unset')),
  );
  const selected = $derived(item.choices.find((choice) => choice.raw_value === text));
  let picking = $state(false);
  $effect(() => {
    if (!active) picking = false;
  });
  let search = $state('');
  let input = $state<HTMLInputElement>();
  const query = $derived(search.trim().toLowerCase());
  const matches = $derived(
    query
      ? item.choices.filter(
          ({ label, raw_value }) =>
            label.toLowerCase().includes(query) || raw_value.toLowerCase().includes(query),
        )
      : item.choices,
  );

  async function open() {
    search = '';
    picking = true;
    await tick();
    input?.focus();
  }
</script>

{#if item.choices.length < SEARCHABLE_CHOICE_COUNT || !item.can_edit}
  <select
    {id}
    aria-label={label}
    aria-invalid={!!errorId}
    aria-describedby={errorId}
    {disabled}
    value={selected?.raw_value ?? ''}
    onchange={(e) => update(e.currentTarget.value)}
  >
    {#if !item.can_edit}
      <option value={selected?.raw_value ?? ''}>{selected?.label ?? prompt}</option>
    {:else}
      {#if !selected}<option value="" disabled>{prompt}</option>{/if}
      {#each item.choices as option}
        <option value={option.raw_value}>{option.label}</option>
      {/each}
    {/if}
  </select>
{:else}
  <button
    {id}
    class="picker"
    {disabled}
    aria-label={label}
    aria-describedby={errorId}
    aria-haspopup="dialog"
    onclick={open}
  >
    <span>{selected?.label ?? prompt}</span><Icon name="search" />
  </button>
  {#if picking && active}
    <Dialog title={label} onclose={() => (picking = false)} flush>
      <div class="filter">
        <ConsoleSearch
          bind:input
          bind:value={search}
          label={'Search ' + label}
          placeholder="Search choices"
          count={matches.length}
        />
      </div>
      {#each matches as choice}
        <button
          class="choice"
          aria-current={choice === selected ? 'true' : undefined}
          onclick={() => {
            picking = false;
            update(choice.raw_value);
          }}
        >
          <span
            >{choice.label}{#if choice.label !== choice.raw_value}<small>{choice.raw_value}</small
              >{/if}</span
          >
          {#if choice === selected}<Icon name="check" />{/if}
        </button>
      {:else}
        <p role="status">No matching choices.</p>
      {/each}
    </Dialog>
  {/if}
{/if}

<style>
  button {
    text-align: start;
    justify-content: space-between;
    border: 0;
  }
  .picker {
    width: 100%;
    border: 1px solid var(--mod-border-hot);
    background: var(--mod-bg);
    padding-inline: 12px;
    min-width: 0;
  }
  :global(.control-group) > :is(.picker, select) {
    max-width: 60%;
    border-inline-start: 1px solid var(--mod-border);
  }
  .picker span {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .filter {
    position: sticky;
    top: 0;
    z-index: 1;
  }
  .choice {
    width: 100%;
    border-top: 1px solid var(--mod-border);
    overflow-wrap: anywhere;
    scroll-margin-top: var(--control-height);
  }
  .choice[aria-current] {
    background: var(--mod-accent-wash);
  }
  small {
    display: block;
    color: var(--mod-muted);
  }
  p {
    padding-inline: 12px;
  }
</style>
