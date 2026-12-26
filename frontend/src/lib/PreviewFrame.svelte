<script lang="ts">
  let {
    src,
    title,
    phone = false,
    stretch = false,
  }: {
    src: string;
    title: string;
    phone?: boolean;
    stretch?: boolean;
  } = $props();
</script>

<section class="preview-viewport" aria-label="Page preview">
  <iframe {src} {title} class:phone class:stretch sandbox="allow-scripts allow-same-origin"
  ></iframe>
</section>

<style>
  .preview-viewport {
    display: flex;
    justify-content: safe center;
    overflow-x: auto;
  }
  iframe {
    display: block;
    box-sizing: content-box;
    width: calc(100% - 2px);
    height: 600px;
    flex-shrink: 0;
    border: 1px solid var(--mod-border);
    background: var(--mod-bg);
  }
  iframe.phone {
    width: 390px;
  }
  iframe.stretch {
    height: max(520px, calc(100dvh - 280px));
  }
  @media (max-width: 420px) {
    .preview-viewport {
      margin-inline: calc(-1 * var(--layout-gutter));
    }
    iframe:not(.phone) {
      width: 100%;
      border-inline: none;
    }
  }
</style>
