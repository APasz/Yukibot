<script module lang="ts">
  import { createContext } from 'svelte';
  import { recipesSuffix, workspaceUrl, type InstancePath } from '../api';

  const [useItemIcons, setItemIcons] = createContext<{ prefix: string; revision: number }>();
  export { useItemIcons };

  export function provideItemIcons(path: InstancePath) {
    const icons = $state({
      prefix: workspaceUrl(path) + recipesSuffix + '/item-icon?item_id=',
      revision: 0,
    });
    setItemIcons(icons);
  }
</script>

<script lang="ts">
  import Icon from '../../Icon.svelte';
  import type { Cell } from './model';

  let { cell }: { cell: Cell } = $props();
  const icons = useItemIcons();
  const url = $derived(icons.prefix + encodeURIComponent(cell.id));
  let failed = $state.raw<{ url: string; revision: number }>();
</script>

{#if cell.kind === 'tag'}
  <Icon name="tag" />
{:else if failed?.url === url && failed.revision === icons.revision}
  <Icon name="package" />
{:else}
  <img
    src={url}
    draggable="false"
    alt=""
    decoding="async"
    loading="lazy"
    onerror={() => (failed = { url, revision: icons.revision })}
  />
{/if}

<style>
  img {
    width: 100%;
    height: 100%;
    image-rendering: pixelated;
    object-fit: contain;
    display: block;
    pointer-events: none;
  }
</style>
