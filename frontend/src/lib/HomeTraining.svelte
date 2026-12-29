<script lang="ts">
  import { tick } from 'svelte';
  import { prefersReducedMotion } from 'svelte/motion';

  let {
    title,
    visible,
    onunavailable,
  }: {
    title: string;
    visible: boolean;
    onunavailable: () => void;
  } = $props();

  const videoName = 'training.mp4';
  // The first frame is black. Only preview a frame the browser has already buffered.
  const previewSeconds = 0.1;
  let videoSeconds = $state(0);
  let interactive = $state(false);

  async function loadIntro() {
    try {
      return (await import('./HomeTrainingIntro.svelte')).default;
    } catch (error) {
      console.error('Could not load the training intro.', error);
      return null;
    }
  }

  function preview(video: HTMLVideoElement): void {
    const buffered = video.buffered;
    if (buffered.length && buffered.start(0) <= previewSeconds && buffered.end(0) > previewSeconds)
      video.currentTime = previewSeconds;
  }

  async function reveal(video: HTMLVideoElement): Promise<void> {
    // The parent opens the dialog in the same update. Hidden dialogs have no animations.
    await tick();
    if (!video.isConnected) return;
    const [expansion] = video.getAnimations();
    const endMs = Number(expansion?.effect?.getComputedTiming().endTime);
    if (expansion?.playState !== 'running' || !Number.isFinite(endMs)) {
      interactive = true;
      return;
    }
    preview(video);
    // Pausing CSS mid-reveal never settles finished. Bound the wait to the same timeline.
    const finish = () => {
      window.clearTimeout(deadline);
      if (video.isConnected) interactive = true;
    };
    const deadline = window.setTimeout(finish, endMs);
    void expansion.finished.then(finish, finish);
  }

  function play(video: HTMLVideoElement): void {
    if (video.currentTime > 0) video.currentTime = 0;
    void video.play().catch((error: unknown) => {
      // Leave the controls available if autoplay is blocked or playback was interrupted.
      if (
        error instanceof DOMException &&
        (error.name === 'NotAllowedError' || error.name === 'AbortError')
      )
        return;
      if (video.isConnected) onunavailable();
    });
  }

  function releaseOnClose(video: HTMLVideoElement): () => void {
    return () => {
      video.pause();
      video.removeAttribute('src');
      video.load();
    };
  }
</script>

<div class="player">
  {#if !interactive && !prefersReducedMotion.current}
    {#await loadIntro() then Intro}
      {#if Intro}<Intro {videoName} {videoSeconds} />{/if}
    {/await}
  {/if}
  <!-- svelte-ignore a11y_media_has_caption: The local MP4 has no caption track. -->
  <video
    src="/api/home/{videoName}"
    aria-label={title}
    preload="auto"
    playsinline
    inert={!interactive}
    controls={interactive}
    bind:duration={videoSeconds}
    onloadeddata={(event) => {
      if (visible && !interactive) preview(event.currentTarget);
    }}
    onerror={onunavailable}
    {@attach (video) => {
      if (visible) void reveal(video);
    }}
    {@attach interactive ? play : undefined}
    {@attach releaseOnClose}
  ></video>
</div>

<style>
  :global(.dialog-body):has(> .player) {
    display: flex;
    flex-direction: column;
  }
  .player {
    --ratio: calc(16 / 9);
    position: relative;
    flex-basis: min(100cqi / var(--ratio), 65dvh);
    min-height: 0;
    aspect-ratio: var(--ratio);
    margin-inline: auto;
    background: black;
    overflow: hidden;
  }
  video {
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
  }
</style>
