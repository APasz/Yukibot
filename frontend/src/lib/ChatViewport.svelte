<script lang="ts">
  import type { Snippet } from 'svelte';
  import Slider from './Slider.svelte';

  let { children }: { children: Snippet } = $props();

  const presets = { Fit: null, Phone: 390, Tablet: 768, Desktop: 1024 };
  const scale = { min: 240, max: 1920, step: 1 };
  let width = $state<number | null>(null);
  let available = $state(0);

  function bounded(value: number) {
    return Math.min(scale.max, Math.max(scale.min, Math.round(value)));
  }
</script>

<div class="tools">
  <div class="action-group">
    {#each Object.entries(presets) as [name, size]}
      <button aria-pressed={width === size} onclick={() => (width = size)}>{name}</button>
    {/each}
  </div>
  <div class="size">
    <Slider
      label="Resize preview"
      {scale}
      value={width ?? bounded(available)}
      update={(value) => (width = value)}
    />
    <label>
      <input
        type="number"
        aria-label="Width in pixels"
        {...scale}
        value={width ?? available}
        onchange={(event) => {
          const input = event.currentTarget;
          width = input.value ? bounded(input.valueAsNumber) : null;
          input.value = String(width ?? available);
        }}
      /> px
    </label>
  </div>
</div>
<div class="viewport" bind:clientWidth={available}>
  <div class="timeline" style:width={width === null ? '100%' : width + 'px'}>
    {@render children()}
  </div>
</div>

<style>
  .tools,
  .size,
  label {
    display: flex;
    align-items: center;
    gap: 0.5rem;
    min-width: 0;
  }
  .tools {
    flex-wrap: wrap;
    padding: 0.65rem;
    gap: 0.85rem;
  }
  .action-group {
    flex: 1 1 auto;
  }
  button[aria-pressed='true'] {
    background: var(--mod-accent-surface);
    color: var(--mod-accent-text-strong);
    box-shadow: inset 0 2px var(--mod-accent);
  }
  .size {
    flex: 1 1 15rem;
    font-size: 0.8rem;
    color: var(--mod-muted);
  }
  input[type='number'] {
    width: 5rem;
  }
  .viewport {
    overflow-x: auto;
    background: repeating-linear-gradient(135deg, transparent 0 8px, var(--mod-border) 8px 9px);
  }
  .timeline {
    --chat-height: clamp(16rem, 48dvh, 36rem);
    --chat-min-height: 9rem;
    margin-inline: auto;
    background: var(--mod-bg);
  }
  @media (max-width: 820px) {
    .timeline {
      --chat-height: 32dvh;
    }
  }
</style>
