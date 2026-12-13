<script lang="ts" module>
  export type IconName =
    'home' | 'menu' | 'activity' | 'speed' | 'history' | 'expand' | 'close' | 'marker';
</script>

<script lang="ts">
  let { name }: { name: IconName } = $props();
  const paths: Record<IconName, string> = {
    home: 'm3 10 9-7 9 7 M5 9v12h5v-7h4v7h5V9',
    menu: 'M4 6h16 M4 12h16 M4 18h16',
    activity: 'M3 12h4l3-8 4 16 3-8h4',
    speed: 'M4 19a10 10 0 1 1 16 0 M12 14l5-7 M7 19h10',
    history: 'M3 4v6h6 M3 10a9 9 0 1 1 1 8 M12 7v5l3 2',
    expand: 'M9 3H3v6 M15 3h6v6 M21 15v6h-6 M9 21H3v-6',
    close: 'm6 6 12 12 M6 18 18 6',
    marker: 'M5 21V3h14l-3 5 3 5H5',
  };
</script>

<svg
  class="icon"
  viewBox="0 0 24 24"
  fill="none"
  stroke="currentColor"
  stroke-width="1.7"
  stroke-linecap="square"
  stroke-linejoin="miter"
  aria-hidden="true"
>
  <path d={paths[name]} />
</svg>
