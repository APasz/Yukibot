<script lang="ts">
  import { preventImplicitSubmit } from './gestures';
  import SelectionLabel from './SelectionLabel.svelte';
  import ToggleRail from './ToggleRail.svelte';

  let {
    label,
    options,
    disabled,
    checked = $bindable(),
  }: {
    label: string;
    options: readonly [left: string, right: string];
    disabled?: boolean;
    checked: boolean;
  } = $props();

  const id = $props.id();
</script>

<div class="latch" role="radiogroup" aria-labelledby={id}>
  <span {id}>{label}</span>
  {#each options as option, index}
    <label>
      <input
        type="radio"
        name={id}
        value={index === 1}
        bind:group={checked}
        {disabled}
        onkeydown={preventImplicitSubmit}
      />
      <SelectionLabel text={option} checkmark={false} />
    </label>
  {/each}
  <ToggleRail side={checked ? 'right' : 'left'} />
</div>

<style>
  .latch {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    align-items: center;
    row-gap: 2px;
    min-height: 56px;
  }
  span {
    grid-column: 1 / -1;
    padding-inline: 6px;
    font-weight: 600;
  }
  label {
    display: grid;
    padding-inline: 2px;
    color: var(--mod-muted);
    text-wrap: balance;
  }
  label:has(:enabled:hover:not(:checked)) {
    color: var(--mod-text);
  }
  label:has(:checked) {
    color: var(--mod-accent-text);
    font-weight: var(--selection-checked-weight);
  }
  /* Each option owns its half of the title and rail as well as its label. */
  .latch input {
    width: 50%;
  }
  .latch label + label input {
    left: 50%;
  }
</style>
