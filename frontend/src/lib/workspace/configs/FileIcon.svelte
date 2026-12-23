<script lang="ts">
  import Icon from '../../Icon.svelte';
  import { extension } from './catalogue';

  let { path }: { path: string } = $props();
  const ext = $derived(extension(path));
</script>

<span aria-hidden="true">
  {#if ext === 'js'}<b style="color:var(--mod-warning)">JS</b>
  {:else if ext === 'json'}<b style="color:var(--mod-positive)">{'{}'}</b>
  {:else if ext === 'xml'}<b style="color:var(--mod-info)">{'<>'}</b>
  {:else if ext === 'properties'}<i><Icon name="settings" /></i>
  {:else if ext === 'dat'}<Icon name="package" />
  {:else}<Icon name="document" />{/if}
</span>

<style>
  span {
    color: var(--mod-accent-text);
    display: inline-grid;
    place-items: center;
    flex: none;
    width: 16px;
    font: 700 12px/1 monospace;
  }
  i {
    display: contents;
    color: var(--mod-info);
  }
</style>
