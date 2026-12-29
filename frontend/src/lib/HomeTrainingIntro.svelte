<script lang="ts">
  import Icon, { type IconName } from './Icon.svelte';
  import { duration } from './metrics';

  let { videoName, videoSeconds }: { videoName: string; videoSeconds: number } = $props();

  const rowHeight = 60;
  const command = 'admin.sh';
  const files = $derived([
    { icon: 'folder', name: 'apps/' },
    { icon: 'folder', name: 'configs/' },
    { icon: 'document', name: 'users.json' },
    { icon: 'terminal', name: command },
    { icon: 'film', name: videoName },
  ] as const);
</script>

{#snippet glyph(name: IconName, x = 0, y = 0)}
  <svg {x} {y} width="25" height="25" aria-hidden="true">
    <Icon {name} />
  </svg>
{/snippet}

<svg
  class="session"
  viewBox="0 0 800 450"
  role="img"
  aria-label="Yukibot on Yuki. Admin access? Training first."
>
  <path class="rail" d="M0 0H800V58H0z M0 399H800V450H0z" />
  <path class="separator" d="M0 58H800 M302 0V399 M0 399H800" />
  <g class="accent">
    {@render glyph('terminal', 18, 16)}
    <text x="55" y="37">root@yukibot</text>
    {@render glyph('chat', 329, 16)}
  </g>
  <text class="system" x="366" y="37">Yukibot</text>

  {#each files as file, index (file.name)}
    {@const selected = file.name === videoName}
    <g transform="translate(0 {87 + index * rowHeight})" class:selected>
      {#if file.name === command}
        <g class="selection" style:--row-height="{rowHeight}px">
          <rect y="-13" width="301" height="51" fill="var(--mod-accent-panel)" />
          <rect y="-13" width="5" height="51" class="accent" />
        </g>
      {/if}
      <g class:accent={!selected}>{@render glyph(file.icon, 35)}</g>
      <text x="77" y="21">{file.name}</text>
    </g>
  {/each}

  <g class="chat">
    <g transform="translate(550 177)">
      <g class="cat">
        <path
          d="M-73-7 -75-69 -30-45Q0-52 30-45L75-69 73-7Q89 13 71 46Q57 64 0 64T-71 46Q-89 13-73-7Z"
          fill="var(--mod-accent-panel)"
          stroke="var(--mod-accent-text)"
          stroke-width="5"
        />
        {#each [-1, 1] as side}
          <g transform="scale({side} 1)">
            <path d="M-61-45 -43-34 -61-24Z" fill="var(--blush)" />
            <path d="M-57 17l-32-5 M-57 26l-31 4" stroke="var(--mod-accent-text)" />
            <rect x="-49" y="22" width="17" height="6" rx="3" fill="var(--blush)" />
          </g>
        {/each}
        <path d="M-14 24Q-7 35 0 22Q7 35 14 24" fill="none" stroke="currentColor" />
        <path d="M-6 13H6L0 19Z" fill="var(--blush)" />
        {#each [0, 60, 120, 180, 240, 300] as angle}
          <path
            d="M0 0V-11 M-4-8 0-5 4-8"
            transform="translate(0 -23) rotate({angle})"
            stroke="var(--mod-accent-text)"
            stroke-width="1.4"
            fill="none"
          />
        {/each}
        <circle cx="-30" cy="5" r="6" />
        <circle class="eye" cx="30" cy="5" r="6" />
        <path class="wink" d="M23 6 37 1 M23 6 37 11" stroke="currentColor" />
      </g>
      <g class="stars">
        {#each ['-99 -37', '109 6', '90 -50'] as offset}
          <path transform="translate({offset})" d="M0-14 3-3 12 0 3 3 0 14-3 3-12 0-3-3Z" />
        {/each}
      </g>
    </g>
    <text class="question" x="550" y="319">Admin access?</text>
    <text class="answer accent" x="550" y="319">Training first.</text>
  </g>
  <g class="file-info">
    <text x="325" y="375">{videoName}</text>
    {#if Number.isFinite(videoSeconds) && videoSeconds > 0}
      <text x="777" y="375" text-anchor="end" fill="var(--mod-muted)"
        >{duration(videoSeconds * 1000)}</text
      >
    {/if}
  </g>
  <rect class="accent" y="399" width="139" height="51" />
  <text x="25" y="433" fill="var(--mod-bg)" font-weight="bold">[root]</text>
  <text x="161" y="432" fill="var(--mod-muted)">0:shell</text>
  <text x="306" y="432">1:files<tspan class="previous">*</tspan></text>
  <text x="625" y="432" class="accent">2:yukibot<tspan class="selected">*</tspan></text>
</svg>

<style>
  .session {
    display: block;
    width: 100%;
    height: 100%;
    --blush: #f2a4c9;
    background: color-mix(in srgb, var(--mod-accent) 5%, var(--mod-card));
    fill: currentColor;
    font:
      500 23px ui-monospace,
      SFMono-Regular,
      Consolas,
      monospace;
  }
  .rail {
    fill: var(--mod-card-2);
  }
  .separator {
    stroke: var(--mod-border-hot);
    stroke-width: 1.5;
  }
  .accent {
    color: var(--mod-accent-text);
    fill: currentColor;
  }
  .system {
    font: 700 23px var(--ui-font);
  }
  .cat {
    stroke-width: 4;
    stroke-linecap: round;
    stroke-linejoin: round;
  }
  .stars {
    fill: var(--mod-warning-text);
  }
  .chat text {
    text-anchor: middle;
    font-size: 30px;
    font-weight: 700;
  }
  @container modal (max-width: 440px) {
    .session {
      font-size: 26px;
    }
    .chat text {
      font-size: 34px;
    }
  }

  :global(dialog):has(.session) {
    --takeover: 2.5s ease-in-out both;
    animation: nudge var(--takeover);
  }
  .session + :global(video) {
    transform-origin: top left;
    animation: expand var(--takeover);
  }
  .cat {
    animation: nod var(--takeover);
  }
  .eye,
  .wink,
  .stars {
    animation: wink var(--takeover);
  }
  .stars {
    --rest: 0.35;
  }
  .question,
  .answer {
    animation: reply var(--takeover);
  }
  .selection {
    animation: select-file var(--takeover);
  }
  .previous,
  .selected {
    animation: select var(--takeover);
  }
  .selected {
    color: var(--blush);
    fill: currentColor;
  }
  .eye,
  .question,
  .previous {
    --rest: 1;
    --active: 0;
  }
  .chat {
    animation: hide-chat var(--takeover);
  }
  .file-info {
    animation: caption var(--takeover);
  }

  @keyframes nudge {
    0%,
    32%,
    51%,
    100% {
      transform: none;
    }
    42% {
      transform: rotate(-0.6deg);
    }
    72% {
      transform: scale(1.02);
    }
  }
  @keyframes nod {
    0%,
    12%,
    39%,
    100% {
      transform: none;
    }
    26% {
      transform: translateY(-7px) rotate(6deg);
    }
  }
  @keyframes wink {
    0%,
    15%,
    45%,
    100% {
      opacity: var(--rest, 0);
    }
    22%,
    39% {
      opacity: var(--active, 1);
    }
  }
  @keyframes reply {
    0%,
    19% {
      opacity: var(--rest, 0);
    }
    25%,
    100% {
      opacity: var(--active, 1);
    }
  }
  @keyframes select-file {
    0%,
    30% {
      transform: none;
    }
    37%,
    100% {
      transform: translateY(var(--row-height));
    }
  }
  @keyframes select {
    0%,
    28% {
      opacity: var(--rest, 0);
    }
    34%,
    100% {
      opacity: var(--active, 1);
    }
  }
  @keyframes hide-chat {
    0%,
    53% {
      opacity: 1;
    }
    62%,
    100% {
      opacity: 0;
    }
  }
  @keyframes caption {
    0%,
    53%,
    86%,
    100% {
      opacity: 0;
    }
    62%,
    72% {
      opacity: 1;
    }
  }
  @keyframes expand {
    0%,
    53% {
      opacity: 0;
    }
    62%,
    100% {
      opacity: 1;
    }
    0%,
    72% {
      transform: translate(40.625%, 18.44%) scale(0.565);
      outline: 4px solid var(--mod-accent-text);
    }
    100% {
      transform: none;
      outline: 0 solid transparent;
    }
  }
</style>
