<script lang="ts" module>
  const files = import.meta.glob<string>('../../../../../resources/artwork/factorio/*.png', {
    eager: true,
    query: '?url',
    import: 'default',
  });
  const images = new Map(
    Object.entries(files).map(([file, url]) => [file.slice(file.lastIndexOf('/') + 1, -4), url]),
  );
  const aliases = new Map([
    ['trees', 'tree-01'],
    ['rocks', 'big-rock'],
    ['starting_area_moisture', 'water'],
    ['enemy-base', 'biter-spawner'],
    ['vulcanus_volcanism', 'big-rock'],
    ['gleba_plants', 'tree-01'],
    ['gleba_enemy_base', 'pentapod-egg'],
    ['fulgora_islands', 'water'],
  ]);
</script>

<script lang="ts">
  import Icon from '../../Icon.svelte';
  let { name, planet }: { name: string; planet?: string | null } = $props();
  const prefix = $derived(planet ? planet.toLowerCase() + '_' : '');
  const slug = $derived(name.startsWith(prefix) ? name.slice(prefix.length) : name);
  const image = $derived(images.get(aliases.get(name) ?? slug.toLowerCase().replaceAll('_', '-')));
</script>

{#if image}
  <img src={image} alt="" />
{:else}
  <Icon name="package" />
{/if}

<style>
  /* The left square is the full-resolution sprite. Smaller mipmaps follow it. */
  img {
    width: var(--sprite, 26px);
    height: var(--sprite, 26px);
    flex: none;
    display: block;
    object-fit: cover;
    object-position: left;
    filter: drop-shadow(0 1px 2px #0009);
  }
</style>
