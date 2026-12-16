<script lang="ts">
  import type { components } from '../generated/api';
  let { configuration }: { configuration: components['schemas']['StatusPageConfiguration'] } =
    $props();
  const illustration = $derived(
    configuration.icon_markup
      ? `data:image/svg+xml,${encodeURIComponent(configuration.icon_markup)}`
      : undefined,
  );
</script>

<section
  class="page-hero status-page"
  style:border-color={configuration.accent_color_hex}
  aria-labelledby="status-title"
>
  <div class="status-content">
    <div class="status-kicker">
      <span class={`badge tone-${configuration.badge_tone}`}>{configuration.badge_text}</span>
      {#if configuration.context_label}<span class="muted">{configuration.context_label}</span>{/if}
    </div>
    <h1 id="status-title">{configuration.title}</h1>
    <p class="status-support">{configuration.support_text}</p>
    {#if configuration.detail_text}
      <div class="status-detail">
        {#if configuration.detail_label}<h2>{configuration.detail_label}</h2>{/if}
        <pre>{configuration.detail_text}</pre>
      </div>
    {/if}
    {#if configuration.actions.length}
      <nav class="status-actions" aria-label="Recovery actions">
        {#each configuration.actions as action}
          <a
            href={action.url}
            target={action.new_tab ? '_blank' : undefined}
            rel={action.new_tab ? 'noopener' : undefined}>{action.label}</a
          >
        {/each}
      </nav>
    {/if}
  </div>
  {#if illustration}<img
      class="status-illustration"
      src={illustration}
      alt=""
      width="160"
      height="160"
    />{/if}
</section>

<style>
  .status-page {
    display: flex;
    align-items: start;
    justify-content: space-between;
    gap: 32px;
  }
  .status-content {
    display: grid;
    gap: 20px;
    min-width: 0;
    flex: 1;
  }
  .status-kicker,
  .status-actions {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 12px;
  }
  .status-support {
    color: var(--mod-muted);
    max-width: 65ch;
    font-size: 0.9rem;
  }
  .status-detail {
    display: grid;
    gap: 8px;
    padding-top: 16px;
    border-top: 1px solid var(--mod-border);
  }
  .status-detail h2 {
    color: var(--mod-muted);
    font-size: 0.75rem;
  }
  pre {
    margin: 0;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
    font-size: 0.8rem;
  }
  .status-actions a {
    display: inline-flex;
    align-items: center;
    min-height: var(--control-height);
    padding: 8px 14px;
    border: 1px solid var(--mod-border-hot);
    font-size: 0.8rem;
  }
  .status-actions a:hover {
    border-color: var(--mod-accent);
  }
  .status-illustration {
    flex-shrink: 0;
    max-width: 25%;
    height: auto;
  }
  @media (max-width: 600px) {
    .status-page {
      flex-direction: column-reverse;
      gap: 16px;
    }
    .status-illustration {
      width: 96px;
      max-width: 100%;
      align-self: end;
    }
  }
</style>
