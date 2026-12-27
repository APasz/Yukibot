<script lang="ts">
  import Icon from '../Icon.svelte';
  import rules from '../../generated/artwork-import.json';
  import { dataSize } from '../metrics';
  import { appPage, type ArtworkSlot, type InstancePath } from './api';
  import type { Configuration, Runtime } from './model';
  import ArtworkPanel from './ArtworkPanel.svelte';
  const slots: ArtworkSlot[] = ['banner', 'icon'];

  let {
    path,
    config,
    runtime,
    unavailable,
  }: {
    path: InstancePath;
    config: Configuration;
    runtime: Runtime;
    unavailable: boolean;
  } = $props();
</script>

<section class="artwork" aria-label="Instance artwork">
  <header>
    <a href={appPage(path, 'mods')}><Icon name="arrow-left" /> Back to app</a>
    <h2>{config.title}</h2>
    <p>Changes apply to everyone on this instance.</p>
  </header>
  {#if unavailable}
    <p class="notice" role="status">Waiting for the instance to reconnect…</p>
  {/if}
  <div class="slots">
    {#each slots as slot}
      <ArtworkPanel {slot} {path} {config} {runtime} {unavailable} />
    {/each}
  </div>
  <p class="formats">
    Upload a YKArt package, SVG, static WebP, PNG or JPEG up to {dataSize(rules.maxBytes)}. Prepare
    the image at the required size before uploading. Files are checked after EXIF orientation and
    keep their original framing.
  </p>
</section>

<style>
  .artwork {
    display: grid;
    gap: var(--layout-gap);
    min-width: 0;
    padding-block: var(--panel-padding);
  }
  header {
    display: grid;
    gap: 6px;
  }
  a {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    justify-self: start;
    min-height: var(--control-height);
    color: var(--mod-accent-text);
    font-weight: 650;
    font-size: 0.85rem;
  }
  a:hover {
    text-decoration: underline;
  }
  h2,
  p {
    margin: 0;
  }
  h2 {
    font-size: clamp(1.3rem, 3vw, 2rem);
  }
  header p,
  .formats {
    font-size: 0.875rem;
    color: var(--mod-muted);
    line-height: 1.5;
  }
  .slots {
    display: grid;
    grid-template-columns: minmax(0, 1fr) minmax(280px, 25%);
    align-items: start;
    gap: var(--layout-gap);
  }
  @media (max-width: 850px) {
    .slots {
      grid-template-columns: minmax(0, 1fr);
    }
  }
</style>
