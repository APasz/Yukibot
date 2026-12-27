<script lang="ts">
  import { untrack } from 'svelte';
  import type { Runtime } from './model';
  import type { InstancePath } from './api';
  import {
    channelOpacity,
    loadBanner,
    mountLayer,
    updateChannels,
    type InstalledArtwork,
    type BannerCanvas,
    type ChannelValues,
  } from './banner';

  let {
    path,
    banner,
    installed,
    label,
    failed = $bindable(false),
  }: {
    path: InstancePath;
    banner: Runtime['banner'];
    installed?: InstalledArtwork;
    label?: string;
    failed?: boolean;
  } = $props();

  // Only a change of canvas or instance should restart an in-flight layer request.
  const identity = $derived(installed?.identity ?? banner?.identity);
  let prepared = $state.raw<BannerCanvas>();
  let canvas = $state.raw<BannerCanvas>();
  $effect(() => {
    if (!identity) return;
    const request = new AbortController();
    const previous = untrack(() => canvas);
    const metadata = untrack(() => installed);
    prepared = undefined;
    failed = false;
    void loadBanner(path, identity, request.signal, previous, metadata).then(
      (loaded) => {
        if (!request.signal.aborted) prepared = loaded;
      },
      () => {
        if (request.signal.aborted) return;
        // A failed layer makes the whole replacement unusable.
        request.abort();
        canvas = undefined;
        failed = true;
      },
    );
    return () => request.abort();
  });

  // The manager can receive saved bindings before the stream has their resolved values.
  const values = $derived.by(() => {
    if (!installed) return banner?.values;
    if (!installed.bindings.length) return {};
    return banner?.revision === installed.revision ? banner.values : undefined;
  });
  const ready = $derived(values !== undefined);
  $effect(() => {
    if (prepared && prepared.identity === identity && ready) canvas = prepared;
  });

  function applyChannels(element: HTMLElement) {
    let applied: ChannelValues = {};
    $effect(() => {
      // Freeze the visible canvas while the next one is being prepared.
      if (canvas?.identity !== identity || !values) return;
      updateChannels(element.style, applied, values);
      applied = values;
    });
  }
</script>

{#if canvas}
  {#key canvas}
    <div class="banner" role="img" aria-label={label} aria-hidden={!label}>
      <div
        class="canvas"
        style:--ratio={canvas.ratio}
        style:--x={`${canvas.focus.x * 100}%`}
        style:--y={`${canvas.focus.y * 100}%`}
        {@attach applyChannels}
      >
        {#each canvas.layers as { image, layer }}
          <div
            class="layer"
            style:opacity={channelOpacity(layer.channel, layer.opacity)}
            {@attach (element) => mountLayer(element, image)}
          ></div>
        {/each}
      </div>
    </div>
  {/key}
{/if}

<style>
  .banner {
    position: absolute;
    inset: 0;
    container-type: size;
    overflow: clip;
    pointer-events: none;
    --channel-transition: opacity var(--artwork-fade, 250ms);
  }
  .canvas {
    position: absolute;
    width: max(100cqw, 100cqh * var(--ratio));
    aspect-ratio: var(--ratio);
    left: var(--x);
    top: var(--y);
    transform: translate(calc(-1 * var(--x)), calc(-1 * var(--y)));
  }
  .layer {
    position: absolute;
    inset: 0;
    transition: var(--channel-transition);
  }
  .layer > :global(img) {
    display: block;
    width: 100%;
    height: 100%;
  }
  @media (prefers-reduced-motion: reduce) {
    .banner {
      --channel-transition: none;
    }
  }
</style>
