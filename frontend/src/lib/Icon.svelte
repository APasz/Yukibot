<script lang="ts" module>
  export type IconName =
    | 'menu'
    | 'activity'
    | 'speed'
    | 'history'
    | 'expand'
    | 'close'
    | 'marker'
    | 'spinner'
    | 'check'
    | 'alert'
    | 'shield-check'
    | 'pin'
    | 'branch';
  const paths: Record<IconName, string> = {
    menu: 'M4 6h16 M4 12h16 M4 18h16',
    activity: 'M3 12h4l3-8 4 16 3-8h4',
    speed: 'M4 19a10 10 0 1 1 16 0 M12 14l5-7 M7 19h10',
    history: 'M3 4v6h6 M3 10a9 9 0 1 1 1 8 M12 7v5l3 2',
    expand: 'M9 3H3v6 M15 3h6v6 M21 15v6h-6 M9 21H3v-6',
    close: 'm6 6 12 12 M6 18 18 6',
    marker: 'M5 21V3h14l-3 5 3 5H5',
    spinner: 'M12 3a9 9 0 1 1-9 9',
    check: 'm5 12 4 4L19 6',
    alert: 'M12 3 2 21h20L12 3 M12 9v5 M12 17v1',
    'shield-check': 'M12 3 3 6v6c0 5 9 9 9 9s9-4 9-9V6l-9-3 M8 12l3 3 5-6',
    pin: 'm16 3 5 5-4 1-4 4v4l-6-6h4l4-4z M9 15l-6 6',
    branch: 'M6 3v18 M6 15c0-5 12-1 12-7V3 M3 3h6 M3 21h6 M15 3h6',
  };
</script>

<script lang="ts">
  let { name }: { name: IconName } = $props();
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
