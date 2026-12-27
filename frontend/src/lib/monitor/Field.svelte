<script lang="ts">
  import type { Snippet } from 'svelte';
  import { tooltipText } from '../tooltips';

  type Attributes = {
    id: string;
    name: string;
    'aria-invalid': boolean;
    'aria-describedby'?: string;
    oninput: () => void;
  };

  let {
    label,
    name,
    error,
    oninput,
    children,
  }: {
    label: string;
    name: string;
    error?: string;
    oninput: () => void;
    children: Snippet<[Attributes]>;
  } = $props();
  const id = $props.id();
</script>

<div class="field-cell">
  <label class="field-label" for={id}>{label}</label>
  {@render children({
    id,
    name,
    oninput,
    'aria-invalid': !!error,
    'aria-describedby': error ? id + '-error' : undefined,
  })}
  {#if error}
    <span class="field-error" role="alert" id={id + '-error'}>{tooltipText(error)}</span>
  {/if}
</div>
