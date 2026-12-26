<script lang="ts" module>
  const refreshPath = 'M20 8a8 8 0 0 0-14-2L3 9 M3 4v5h5 M4 16a8 8 0 0 0 14 2l3-3 M16 15h5v5';
  const eyePath =
    'M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z M15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0';
  const paths = {
    crafting: 'M3 3h18v18H3z M3 9h18 M3 15h18 M9 3v18 M15 3v18',
    globe: 'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0 M3 12h18 M12 3q-8 9 0 18 8-9 0-18',
    shuffle: 'M3 6h3c5 0 7 12 12 12h3 M18 15l3 3-3 3 M3 18h3q2 0 4-3 M14 9q2-3 4-3h3 M18 3l3 3-3 3',
    tag: 'M3 4h8l10 10-7 7L3 10z M7 8h.1',
    text: 'M4 5h16 M4 10h13 M4 15h16 M4 20h9',
    skull: 'M6 16a8 8 0 1 1 12 0v4H6z M10 20v-3 M14 20v-3 M8 10h1v2H8z M15 10h1v2h-1z',
    claw: 'M5 21 9 6l2-3-1 5z M12 21l3-15 2-3-1 5z M18 21l2-14 2-3-1 6z',
    paw: 'M12 12c3 0 7 4 6 7-1 3-4 1-6 1s-5 2-6-1c-1-3 3-7 6-7Z M6 10a2 2.5 0 1 1-4 0 2 2.5 0 1 1 4 0M11 6a2 2.5 0 1 1-4 0 2 2.5 0 1 1 4 0M17 6a2 2.5 0 1 1-4 0 2 2.5 0 1 1 4 0M22 10a2 2.5 0 1 1-4 0 2 2.5 0 1 1 4 0',
    crown: 'M3 6l5 5 4-7 4 7 5-5-2 11H5z M6 20h12',
    radiation:
      'M14 12a2 2 0 1 1-4 0 2 2 0 1 1 4 0 M7 12H2a10 10 0 0 1 5-8.66L9.5 7.7A5 5 0 0 0 7 12z M17 12h5a10 10 0 0 0-5-8.66L14.5 7.7A5 5 0 0 1 17 12z M9.5 16.3 7 20.66a10 10 0 0 0 10 0l-2.5-4.36a5 5 0 0 1-5 0z',
    calendar: 'M3 5h18v16H3z M3 10h18 M8 3v4 M16 3v4 M8 14h1 M12 14h1 M8 17h1',
    timer: 'M20 14a8 8 0 1 1-16 0 8 8 0 1 1 16 0 M9 2h6 M12 2v4 M18 8l2-2 M12 14l3-4',
    star: 'M12 3l3 6 6 1-4.5 4.5 1 6.5-5.5-3-5.5 3 1-6.5L3 10l6-1z',
    search: 'M17 10.5a6.5 6.5 0 1 1-13 0 6.5 6.5 0 1 1 13 0 M15 15l6 6',
    contract: 'M3 9h6V3 M15 3v6h6 M21 15h-6v6 M9 21v-6H3',
    pause: 'M8 5v14 M16 5v14',
    play: 'M6 4l14 8-14 8z',
    external: 'M13 3h8v8 M21 3L10 14 M10 5H4v15h15v-6',
    link: 'M9 7H7a5 5 0 0 0 0 10h2 M15 7h2a5 5 0 0 1 0 10h-2 M8 12h8',
    unlink: 'M5 7.4A5 5 0 0 0 7 17h2 M15 7h2a5 5 0 0 1 2 9.6 M3 3l18 18',
    grid: 'M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z',
    document: 'M5 3h9l5 5v13H5z M14 3v6h5 M9 13h6 M9 17h4',
    layout: 'M3 4h18v16H3z M3 12h8 M11 4v16 M11 15h10',
    cpu: 'M5 5h14v14H5z M9 9h6v6H9z M9 2v3 M15 2v3 M9 19v3 M15 19v3 M2 9h3 M2 15h3 M19 9h3 M19 15h3',
    ram: 'M2 6h20v11H2z M6 10v3 M10 10v3 M14 10v3 M18 10v3 M5 17v2 M9 17v2 M15 17v2 M19 17v2',
    disk: 'M6 4h12l3 10v5H3v-5L6 4z M3 14h18 M16 16.5h2 M6 16.5h.1',
    signal: 'M4 20v-3 M9 20v-7 M14 20V9 M19 20V5',
    disabled: 'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0 M6 6l12 12',
    'chevrons-up': 'M5 19l7-7 7 7 M5 11l7-7 7 7',
    'chevrons-down': 'M5 5l7 7 7-7 M5 13l7 7 7-7',
    package: 'M12 3 3 7.5v9L12 21l9-4.5v-9L12 3 M3 7.5l9 4.5 9-4.5 M12 12v9 M7.5 5.25l9 4.5',
    chat: 'M21 11.5a8.5 8.5 0 0 1-12.3 7.6L3 21l1.9-5.7A8.5 8.5 0 1 1 21 11.5 M8 11h8 M8 15h5',
    hand: 'M7 12V5a1.5 1.5 0 0 1 3 0v6-8a1.5 1.5 0 0 1 3 0v8-6a1.5 1.5 0 0 1 3 0v6-3a1.5 1.5 0 0 1 3 0v7a7 7 0 0 1-12 5l-5-7a2 2 0 0 1 3-2l2 2z',
    location: 'M20 10c0 5-8 12-8 12S4 15 4 10a8 8 0 1 1 16 0z M15 10a3 3 0 1 1-6 0 3 3 0 1 1 6 0',
    route:
      'M8 5a3 3 0 1 1-6 0 3 3 0 1 1 6 0 M8 5h10a3.5 3.5 0 1 1 0 7H6a3.5 3.5 0 1 0 0 7h10 M22 19a3 3 0 1 1-6 0 3 3 0 1 1 6 0',
    fit: 'M3 8V3h5 M16 3h5v5 M21 16v5h-5 M8 21H3v-5 M9 9h6v6H9z',
    crosshair: 'M20 12a8 8 0 1 1-16 0 8 8 0 1 1 16 0 M12 1v6 M12 17v6 M1 12h6 M17 12h6',
    pencil: 'M3 21l5-1L21 7l-4-4L4 16z M14 6l4 4',
    minus: 'M5 12h14',
    map: 'm9 18-6 3V6l6-3 6 3 6-3v15l-6 3-6-3 M9 3v15 M15 6v15',
    players:
      'M3 21v-2a6 6 0 0 1 12 0v2 M12 7a3 3 0 1 1-6 0 3 3 0 0 1 6 0 M16 4a3 3 0 0 1 0 6 M19 21v-2a6 6 0 0 0-3-5',
    memory:
      'M3 6h18v12H3z M7 3v3 M12 3v3 M17 3v3 M7 18v3 M12 18v3 M17 18v3 M7 10v4 M12 10v4 M17 10v4',
    menu: 'M4 6h16 M4 12h16 M4 18h16',
    'chevron-down': 'm6 9 6 6 6-6',
    eye: eyePath,
    'eye-off': `${eyePath} M3 3l18 18`,
    activity: 'M3 12h4l3-8 4 16 3-8h4',
    speed: 'M4 19a10 10 0 1 1 16 0 M12 14l5-7 M7 19h10',
    history: 'M3 4v6h6 M3 10a9 9 0 1 1 1 8 M12 7v5l3 2',
    more: 'M5 12h.01 M12 12h.01 M19 12h.01',
    expand: 'M9 3H3v6 M15 3h6v6 M21 15v6h-6 M9 21H3v-6',
    close: 'm6 6 12 12 M6 18 18 6',
    trash: 'M4 7h16 M6 7l1 14h10l1-14 M9 7V4h6v3 M10 11v6 M14 11v6',
    checklist: 'M9 6h12 M9 12h12 M9 18h12 M2 5l2 2 3-4 M2 11l2 2 3-4 M2 17l2 2 3-4',
    mountains: 'M2 20 9 4l5 10 3-6 5 12H2z M7 9l2 2 2-2 M14 14l3 6',
    circle: 'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0',
    radio: 'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0 M15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0',
    marker: 'M5 21V3h14l-3 5 3 5H5',
    spinner: 'M12 3a9 9 0 1 1-9 9',
    check: 'm5 12 4 4L19 6',
    alert: 'M12 3 2 21h20L12 3 M12 9v5 M12 17v1',
    'shield-check': 'M12 3 3 6v6c0 5 9 9 9 9s9-4 9-9V6l-9-3 M8 12l3 3 5-6',
    pin: 'm16 3 5 5-4 1-4 4v4l-6-6h4l4-4z M9 15l-6 6',
    branch: 'M6 3v18 M6 15c0-5 12-1 12-7V3 M3 3h6 M3 21h6 M15 3h6',
    refresh: refreshPath,
    repeat: 'M16 2l4 4-4 4 M20 6H7a4 4 0 0 0-4 4v2 M8 22l-4-4 4-4 M4 18h13a4 4 0 0 0 4-4v-2',
    terminal: 'M3 5h18v14H3z M7 9l3 3-3 3 M13 15h4',
    monitor: 'M3 3h18v14H3z M8 21h8 M12 17v4',
    server: 'M4 3h16v7H4z M4 14h16v7H4z M7 6.5h.01 M7 17.5h.01 M12 6.5h5 M12 17.5h5',
    copy: 'M9 9h12v12H9z M15 9V3H3v12h6',
    pipette: 'm14 5 5 5 M16 3l5 5-3 3-2-2-8 8-4 1 1-4 8-8-2-2z',
    upload: 'M12 16V3 M7 8l5-5 5 5 M4 15v6h16v-6',
    power: 'M12 3v9 M6.3 5.8a9 9 0 1 0 11.4 0',
    save: 'M3 3h14l4 4v14H3z M7 3v6h10V3 M7 21v-8h10v8',
    download: 'M12 3v13 M7 11l5 5 5-5 M4 17v4h16v-4',
    plus: 'M12 5v14 M5 12h14',
    undo: 'M9 4 3 10l6 6 M3 10h10a7 7 0 0 1 7 7v3',
    'arrow-left': 'M20 12H4 M10 6l-6 6 6 6',
    'arrow-right': 'M4 12h16 M14 6l6 6-6 6',
    'log-in': 'M14 3h7v18h-7 M3 12h13 M10 6l6 6-6 6',
    folder: 'M3 7V4h6l3 3h9v13H3z M3 11h18',
    compare: 'M3 4h7v16H3z M14 4h7v16h-7z',
    wrap: 'M3 5h18 M3 11h14a4 4 0 0 1 0 8h-5 M15 16l-3 3 3 3 M3 17h4',
    lock: 'M5 10h14v11H5z M8 10V7a4 4 0 0 1 8 0v3 M12 14v3',
    right: 'M9 6l6 6-6 6',
    stop: 'M5 5h14v14H5z',
    settings:
      'M3 6h4 M11 6h10 M3 12h10 M17 12h4 M3 18h4 M11 18h10 M7 4h4v4H7z M13 10h4v4h-4z M7 16h4v4H7z',
    cloud_sync:
      'M5 16a4 4 0 0 1 0-8 7 7 0 0 1 13-1 4.5 4.5 0 0 1 2 8 M8 20a5 5 0 0 0 8-2 M16 21v-3h-3 M16 12a5 5 0 0 0-8 2 M8 11v3h3',
    network_check:
      'M3 10a14 14 0 0 1 18 0 M6 14a9 9 0 0 1 12 0 M9 18a4 4 0 0 1 6 0 M12 21h.01 M12 14l5-7',
    local_bar: 'M3 3h18l-9 10z M12 13v8 M7 21h10 M7 6h10',
    currency_exchange: `${refreshPath} M12 6v12 M15 8h-4a2 2 0 0 0 0 4h2a2 2 0 0 1 0 4H9`,
    schedule: 'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0 M12 6v6l4 2',
    straighten: 'M2 7h20v10H2z M6 7v5 M10 7v3 M14 7v5 M18 7v3',
    badge:
      'M3 5h18v16H3z M9 3h6v4H9z M10 11a2 2 0 1 1-4 0 2 2 0 0 1 4 0 M5 18v-1a3 3 0 0 1 6 0v1 M14 11h4 M14 15h4',
    info: 'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0 M12 11v6 M12 7v.01',
    logout: 'M10 3H3v18h7 M10 12h11 M16 7l5 5-5 5',
    gamepad:
      'M7 6h10a4 4 0 0 1 4 3l1 8a2 2 0 0 1-3 2l-4-3H9l-4 3a2 2 0 0 1-3-2l1-8a4 4 0 0 1 4-3z M7 9v5 M4.5 11.5h5 M16 10h.01 M19 13h.01',
  };
  export type IconName = keyof typeof paths;
</script>

<script lang="ts">
  let { name, spin = false }: { name: IconName; spin?: boolean } = $props();
</script>

<svg
  class="icon"
  class:spin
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

<style>
  @media (prefers-reduced-motion: no-preference) {
    .spin {
      animation: spin var(--icon-spin-duration, 1s) linear infinite;
    }
  }
  @keyframes spin {
    to {
      transform: rotate(1turn);
    }
  }
</style>
