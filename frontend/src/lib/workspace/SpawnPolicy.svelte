<script lang="ts">
  import { policies, type Policy } from './spawn-pools';

  let {
    label,
    value,
    groups,
    disabled,
    invalid = false,
    update,
  }: {
    label: string;
    value: Policy;
    groups: string[];
    disabled: boolean;
    invalid?: boolean;
    update: (value: Policy) => void;
  } = $props();

  function select(event: Event & { currentTarget: HTMLSelectElement }) {
    const selected = event.currentTarget.value;
    if (Object.hasOwn(policies, selected)) update(selected as keyof typeof policies);
    else if (selected.startsWith('/')) update({ group: selected.slice(1) });
    else throw new Error('Unknown replacement policy.');
  }
</script>

<select
  aria-label={label}
  aria-invalid={invalid}
  {disabled}
  value={typeof value === 'string' ? value : '/' + value.group}
  onchange={select}
>
  {#each Object.entries(policies) as [key, text]}<option value={key}>{text}</option>{/each}
  <optgroup label="Use group">
    {#each groups as group}<option value={'/' + group}>{group}</option>{/each}
  </optgroup>
</select>

<style>
  select {
    min-width: 0;
    width: 100%;
    max-width: 16rem;
    border: 0;
    border-inline-start: 1px solid var(--mod-border);
    align-self: stretch;
  }
</style>
