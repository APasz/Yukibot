<script lang="ts">
  import Icon from '../../Icon.svelte';
  import { bytes } from '../../metrics';
  import type { Part } from './catalogue';

  let {
    label,
    size,
    part,
    owner,
    conflict = false,
  }: {
    label: string;
    size: number;
    part?: Part;
    owner?: string;
    conflict?: boolean;
  } = $props();
  const config = $derived(part === 'config');
</script>

<div class="file">
  <span class="symbol" class:config><Icon name={config ? 'settings' : 'package'} /></span>
  <div>
    <small>{config ? 'Config' : part ? 'Module' : 'Unsupported file'}</small>
    <strong>{label}</strong>
    {#if owner}<small class:conflict>{owner}</small>{/if}
  </div>
  <span>{bytes(size)}</span>
</div>

<style>
  .file {
    display: flex;
    align-items: center;
    gap: 12px;
    padding: 14px 16px;
    min-height: 76px;
    color: var(--mod-muted);
    font-size: 13px;
  }
  .file:not(:last-child) {
    border-bottom: 1px solid var(--mod-border);
  }
  div div {
    display: grid;
    min-width: 0;
    gap: 2px;
  }
  strong {
    font-weight: 620;
    color: var(--mod-text);
    overflow-wrap: anywhere;
  }
  small {
    font-size: 12px;
  }
  .conflict {
    color: var(--mod-warning);
  }
  .symbol {
    display: grid;
    place-items: center;
    flex: none;
    width: 36px;
    height: 36px;
    color: var(--mod-accent-text);
    background: var(--mod-accent-faint);
    border: 1px solid var(--mod-accent-border);
  }
  .config {
    color: var(--mod-positive);
    border-color: color-mix(in srgb, currentColor 32%, transparent);
    background: color-mix(in srgb, currentColor 6%, transparent);
  }
  span:last-child {
    margin-left: auto;
    white-space: nowrap;
    font-variant-numeric: tabular-nums;
  }
</style>
