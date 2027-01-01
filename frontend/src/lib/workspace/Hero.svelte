<script lang="ts">
  import { onDestroy } from 'svelte';
  import { prefersReducedMotion } from 'svelte/motion';
  import AppIcon from '../AppIcon.svelte';
  import { gameLabel } from '../app-icons';
  import AppStateStrip from '../AppStateStrip.svelte';
  import Icon from '../Icon.svelte';
  import Activity from './Activity.svelte';
  import { workspaceArtwork } from './artwork';
  import { artworkIcon, type InstancePath } from './api';
  import Banner from './Banner.svelte';
  import type { Configuration, Runtime } from './model';

  let {
    path,
    config,
    runtime,
    showPlayers,
    nodeDown,
    unavailable,
  }: {
    path: InstancePath;
    config: Configuration;
    runtime: Runtime;
    showPlayers?: () => void;
    nodeDown: boolean;
    unavailable: boolean;
  } = $props();
  const mode = $derived(config.mode);
  const art = $derived(workspaceArtwork(config, runtime, nodeDown));
  const icon = $derived(runtime.icon && !nodeDown ? artworkIcon(path, runtime.icon) : undefined);
  const banner = $derived(nodeDown ? null : runtime.banner);
  let failed = $state(false);
  let scroll = $state(0);
  let statusWidth = $state(0);
  // The strip follows the viewport even when the content snaps to its compact layout.
  const progress = $derived(
    mode === 'compact' ? 1 : prefersReducedMotion.current ? Number(scroll > 0) : scroll,
  );
  let copied = $state(false);
  let timer: ReturnType<typeof setTimeout> | undefined;
  let addressElement = $state<HTMLSpanElement>();
  async function copyAddress() {
    if (!config.address) return;
    try {
      await navigator.clipboard.writeText(config.address);
      copied = true;
      clearTimeout(timer);
      timer = setTimeout(() => {
        copied = false;
      }, 1600);
    } catch {
      if (addressElement) window.getSelection()?.selectAllChildren(addressElement);
    }
  }
  onDestroy(() => clearTimeout(timer));

  function followScroll(hero: HTMLElement) {
    let distance = 1;
    let frame = 0;
    function render() {
      frame = 0;
      scroll = Math.min(1, Math.max(0, -hero.getBoundingClientRect().top / distance));
    }
    function schedule() {
      if (!frame) frame = requestAnimationFrame(render);
    }
    const observer = new ResizeObserver(() => {
      distance = Math.max(1, -parseFloat(getComputedStyle(hero).top));
      schedule();
    });
    observer.observe(hero);
    window.addEventListener('scroll', schedule, { passive: true });
    return () => {
      observer.disconnect();
      window.removeEventListener('scroll', schedule);
      cancelAnimationFrame(frame);
      scroll = 0;
    };
  }
</script>

<section
  class="hero"
  aria-label="App status"
  data-pinned-header={mode !== 'library' ? true : undefined}
  class:compact={mode === 'compact'}
  class:collapsed={progress >= 1 / 3}
  class:library={mode === 'library'}
  class:idle={!runtime.activity.length}
  style:--scroll={scroll}
  style:--progress={progress}
  style:--status-width={`${statusWidth}px`}
  style:--art={art && (!banner || failed) ? `url("${art.src}")` : undefined}
  style:--position={art?.position}
  {@attach mode === 'auto' ? followScroll : undefined}
>
  {#if banner}
    <div class="override">
      <Banner {path} {banner} bind:failed />
    </div>
  {/if}
  <AppStateStrip
    state={runtime.state}
    stale={unavailable || runtime.stale === true}
    orientation="horizontal"
  />
  <div class="identity">
    <div class="icon">
      <AppIcon
        scope={config.scope}
        profile={config.install_profile}
        software={runtime.minecraft_loader}
        override={icon}
        size="fill"
      />
    </div>
    <div class="game">{gameLabel(config.game, config.scope, runtime.minecraft_loader)}</div>
    <h2 class:raised={progress > 0} style={config.title_style ?? undefined}>
      {config.title}
    </h2>
    {#if runtime.activity.length}
      <div class="live"><Activity {runtime} {showPlayers} /></div>
    {/if}
  </div>
  <div class="connection">
    <strong
      bind:offsetWidth={statusWidth}
      role="status"
      class="status tone-{runtime.tone}"
      class:running={runtime.state === 'running'}>{runtime.status}</strong
    >
    {#if config.address}
      <button aria-label={copied ? 'Address copied' : 'Copy join address'} onclick={copyAddress}>
        <span bind:this={addressElement}>{config.address}</span><Icon
          name={copied ? 'check' : 'copy'}
        />
      </button>
    {/if}
    {#if config.direct_address}<small>{config.direct_address}</small>{/if}
  </div>
</section>

<style>
  .hero {
    width: 100%;
    --open: calc(1 - var(--progress));
    --slide: min(1, 2.65 * var(--progress));
    --status-scale: calc(1 - 0.2 * var(--progress));
    --travel: calc(var(--full-height) - var(--short-height));
    --strip-top: calc(var(--scroll) * var(--travel));
    --pad: clamp(14px, 2vw, 24px);
    position: sticky;
    top: calc(-1 * var(--travel));
    height: calc(var(--full-height) + var(--strip-size));
    overflow: clip;
    isolation: isolate;
    background: var(--mod-card);
    z-index: 5;
    color: var(--mod-text);
    flex: none;
  }
  .hero.compact {
    --full-height: var(--short-height);
  }
  .hero.library {
    position: relative;
    top: auto;
  }
  .hero::before,
  .hero::after {
    content: '';
    position: absolute;
    inset: 0;
    z-index: -1;
  }
  .override {
    position: absolute;
    inset: var(--strip-size) 0 0;
    z-index: -1;
  }
  .hero::before {
    background:
      var(--art, none) var(--position, center) / cover no-repeat,
      linear-gradient(
        105deg,
        color-mix(in srgb, var(--app-color) 12%, var(--mod-card)),
        color-mix(in srgb, var(--app-color) 28%, var(--mod-card)) 63%,
        var(--mod-card)
      );
  }
  .hero::after {
    background:
      linear-gradient(
        90deg,
        #08060bf2,
        #0b080ea1 33%,
        transparent 53%,
        transparent 68%,
        #0a080fb3 82%,
        #07060bf5
      ),
      linear-gradient(0deg, #0a0710a3, transparent 36%), rgb(9 7 13 / calc(0.58 * var(--progress)));
    top: calc(var(--strip-top) + var(--strip-size));
  }
  .identity {
    position: absolute;
    inset: var(--strip-size) 39% 0 var(--pad);
    min-width: 0;
  }
  .icon {
    position: absolute;
    width: 32px;
    height: 32px;
    top: calc(50% - 16px + var(--progress) * var(--travel) / 2 - 52px * var(--open));
    outline: 1px solid #ffffff36;
  }
  .game {
    position: absolute;
    bottom: calc(50% + 44px);
    left: 45px;
    font-size: 11px;
    font-weight: 750;
    letter-spacing: 0.14em;
    text-transform: uppercase;
    color: #f4e7e4;
    opacity: clamp(0, calc(1 - 4 * var(--progress)), 1);
  }
  h2,
  .game,
  .connection button span,
  .connection small,
  .status {
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    max-width: 100%;
  }
  h2 {
    position: absolute;
    bottom: calc(48px - 18px * var(--progress));
    transform: translateX(calc(46px * var(--slide))) scale(calc(1 - 0.49 * var(--progress)));
    transform-origin: left bottom;
    max-width: calc(86% + 50% * var(--progress));
    font-size: clamp(42px, 4.75vw, 57px);
    line-height: 1.13;
    letter-spacing: -0.02em;
    margin: 0;
    text-shadow: 0 1px 12px #0a0713;
  }
  .live {
    position: absolute;
    bottom: calc(11px - 10px * var(--progress));
    left: calc(46px * var(--slide));
    width: calc(100% - 48px);
  }
  .idle h2 {
    bottom: calc(40px - 20px * var(--progress));
  }
  .connection {
    position: absolute;
    right: var(--pad);
    top: calc(50% + (var(--strip-size) + var(--progress) * var(--travel)) / 2);
    transform: translateY(-50%);
    display: grid;
    justify-items: end;
    max-width: 34%;
    grid-template-columns: minmax(0, 1fr);
    text-shadow: 0 1px 8px #050508;
  }
  .status {
    color: var(--mod-muted);
    font-size: 20px;
    line-height: 1.25;
    font-weight: 750;
    transform: scale(var(--status-scale));
    transform-origin: right bottom;
  }
  .status::before {
    content: '';
    display: inline-block;
    vertical-align: middle;
    margin-right: 9px;
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: currentColor;
    box-shadow: 0 0 12px currentColor;
  }
  .tone-warn {
    color: var(--mod-warning);
  }
  .tone-red {
    color: var(--mod-negative);
  }
  .tone-purple {
    color: var(--mod-accent-text);
  }
  .tone-purple.running {
    color: var(--mod-positive);
  }
  .connection button {
    border: none;
    background: none;
    padding: 0;
    color: inherit;
    font: 600 14px monospace;
    min-height: 34px;
    max-width: 100%;
    min-width: 0;
  }
  .connection button:hover {
    color: var(--mod-accent-text);
  }
  .connection button :global(.icon) {
    width: 16px;
    height: 16px;
  }
  small {
    font: 12px monospace;
    color: var(--mod-muted);
    opacity: clamp(0, calc(1 - 2 * var(--progress)), 1);
    height: calc(18px * var(--open));
  }
  @media (max-width: 970px) {
    .hero::after {
      background:
        linear-gradient(90deg, #070609e8, #0a081087 47%, #100b1622 61%, #08080ce6),
        linear-gradient(0deg, #08070c91, transparent 42%),
        rgb(8 6 12 / calc(0.55 * var(--progress)));
    }
    h2 {
      transform: translateX(calc(46px * var(--slide))) scale(calc(1 - 0.38 * var(--progress)));
    }
    .connection button {
      font-size: 12px;
    }
  }
  @media (max-width: 700px) {
    .hero {
      --status-space: calc(var(--status-width) * var(--status-scale) + 8px);
    }
    .hero::before {
      background-position: var(--position, center);
    }
    .hero::after {
      background:
        linear-gradient(90deg, #08060de0, transparent 88%),
        linear-gradient(0deg, #08060df5, transparent 87%),
        rgb(8 6 12 / calc(0.62 * var(--progress)));
    }
    .identity {
      right: var(--pad);
    }
    .icon {
      height: 24px;
      width: 24px;
      top: calc(
        15px + (var(--travel) - 3px) * var(--progress) - 32px * var(--progress) * var(--open)
      );
    }
    .game {
      font-size: 10px;
      line-height: 1.4;
      letter-spacing: 0.06em;
      white-space: normal;
      text-wrap: balance;
      max-height: 2lh;
      left: 34px;
      bottom: auto;
      top: 27px;
      translate: 0 -50%;
      right: var(--status-space);
    }
    h2 {
      --shift: calc(33px * var(--slide));
      --scale: calc(1 - 0.35 * var(--progress));
      font-size: clamp(26px, 8.6vw, 40px);
      bottom: calc(72px - 34px * var(--progress));
      transform: translateX(var(--shift)) scale(var(--scale));
    }
    h2.raised {
      max-width: calc((100% - var(--shift) - var(--status-space)) / var(--scale));
    }
    .idle h2 {
      bottom: calc(62px - 36px * var(--progress));
    }
    .idle .icon {
      top: calc(15px + (var(--travel) + 10px) * var(--progress));
    }
    .connection {
      display: contents;
    }
    .status {
      position: absolute;
      right: var(--pad);
      top: calc(var(--strip-size) + 13px + var(--travel) * var(--progress));
      font-size: 14px;
      background: #0c0711bd;
      padding: 5px 7px;
      max-width: 38%;
      transform-origin: right top;
    }
    .status::before {
      width: 6px;
      height: 6px;
    }
    .connection small {
      display: none;
    }
    .connection button {
      position: absolute;
      left: var(--pad);
      bottom: calc(3px - 41px * var(--progress));
      opacity: clamp(0, calc(1 - 3 * var(--progress)), 1);
      min-height: 37px;
      max-width: calc(100% - 2 * var(--pad));
    }
    .collapsed .connection button {
      visibility: hidden;
    }
    .live {
      bottom: calc(38px - 37px * var(--progress));
      left: 0;
      width: 100%;
    }
  }
</style>
