<script module lang="ts">
  import compactCat from '../../../../../resources/artwork/cats/blueprints/blueprint_compact.svg';
  import detailCat from '../../../../../resources/artwork/cats/blueprints/blueprint.svg';
  import type { Blueprint } from './catalogue';

  // The optional local export is fingerprinted by Vite. Only visible images are fetched.
  const images = import.meta.glob<string>('./*.webp', {
    base: '../../../../../resources/blueprint-icons',
    eager: true,
    import: 'default',
    query: '?url&no-inline',
  });
</script>

<script lang="ts">
  let { icon, detail = false }: { icon: Blueprint['icon']; detail?: boolean } = $props();
  const source = $derived(icon && images[`./${icon.id}.webp`]);
  // A new catalogue can retry a transient image failure, even with the same URL.
  let failed = $state.raw<Blueprint['icon']>();
</script>

<span class:detail style:--colour={icon?.colour ?? 'var(--mod-accent)'}>
  {#if source && icon !== failed}
    <img src={source} alt="" onerror={() => (failed = icon)} />
  {:else}
    <img src={detail ? detailCat : compactCat} alt="" />
  {/if}
</span>

<style>
  span {
    display: grid;
    place-items: center;
    flex: none;
    width: var(--thumbnail-width, 82px);
    background-color: color-mix(in srgb, var(--colour) 14%, var(--mod-card-2));
    background-image: var(--blueprint-grid);
    background-size: 12px 12px;
    border-inline-end: 1px solid color-mix(in srgb, var(--colour) 25%, transparent);
  }
  img {
    width: min(70%, 58px);
    aspect-ratio: 1;
    object-fit: contain;
  }
  .detail {
    width: 80px;
    background: none;
    border: none;
  }
  .detail img {
    width: 100%;
    filter: drop-shadow(0 3px 5px #0004);
  }
</style>
