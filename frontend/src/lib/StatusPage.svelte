<script lang="ts">
  import type { components } from '../generated/api';
  import Icon, { type IconName } from './Icon.svelte';
  import { clearRecoveryAttempt, type RecoveryState } from './status';

  let {
    configuration,
    recovery,
    preview = false,
  }: {
    configuration: components['schemas']['StatusPageConfiguration'];
    recovery?: RecoveryState;
    preview?: boolean;
  } = $props();
  const titleId = $props.id();
  const illustration = $derived(
    configuration.icon_markup
      ? `data:image/svg+xml,${encodeURIComponent(configuration.icon_markup)}`
      : undefined,
  );
  const recoveryMessages: Readonly<Record<RecoveryState, string>> = {
    waiting: 'Waiting for the connection. This page will reopen automatically.',
    checking: 'Checking the connection…',
    paused: 'Automatic recovery has paused. You can try again when you are ready.',
    recovered: 'Connection restored. Opening your page…',
  };
  const recoveryIcons: Readonly<Record<RecoveryState, IconName>> = {
    waiting: 'cloud_sync',
    checking: 'spinner',
    paused: 'alert',
    recovered: 'check',
  };
  const recoveryIcon = $derived(preview || !recovery ? 'cloud_sync' : recoveryIcons[recovery]);
  const statusIcon = $derived(
    recovery
      ? recoveryIcon
      : configuration.badge_tone === 'red' || configuration.badge_tone === 'warn'
        ? 'alert'
        : 'info',
  );
</script>

<section class="panel status-page" data-tone={configuration.badge_tone} aria-labelledby={titleId}>
  <div class="status-heading">
    <div class="status-heading-copy">
      <span class="status-indicator"><Icon name={statusIcon} />{configuration.badge_text}</span>
      {#if configuration.context_label}<span class="status-context"
          >{configuration.context_label}</span
        >{/if}
    </div>
    {#if configuration.retry_url || configuration.actions.length}
      <nav class="status-actions action-group" aria-label="Recovery actions">
        {#if configuration.retry_url}<a
            class="primary"
            href={configuration.retry_url}
            onclick={(event) => {
              clearRecoveryAttempt();
              window.yukibotBoot?.retry(event);
            }}><Icon name="refresh" />Try again</a
          >{/if}
        {#each configuration.actions as action}
          <a
            href={action.url}
            target={action.new_tab ? '_blank' : undefined}
            rel={action.new_tab ? 'noopener' : undefined}
          >
            {#if action.label === 'Home'}<Icon name="arrow-left" />{/if}{action.label}
          </a>
        {/each}
      </nav>
    {/if}
  </div>
  <div class="status-main">
    <div class="status-copy">
      <h1 id={titleId}>{configuration.title}</h1>
      <p class="status-support">{configuration.support_text}</p>
    </div>
    {#if illustration}
      <div class="status-figure"><img src={illustration} alt="" width="160" height="160" /></div>
    {/if}
  </div>
  {#if recovery}
    <p class="recovery-message" role="status" aria-live="polite">
      <Icon name={recoveryIcon} />
      <span
        >{preview
          ? 'This page will reopen automatically when the connection returns.'
          : recoveryMessages[recovery]}</span
      >
    </p>
  {/if}
  {#if configuration.detail_text}
    <details class="status-details">
      <summary
        ><Icon name="terminal" /><span>Technical details</span><Icon name="chevron-down" /></summary
      >
      <div class="status-detail-content">
        {#if configuration.detail_label}<p class="eyebrow">{configuration.detail_label}</p>{/if}
        <pre>{configuration.detail_text}</pre>
      </div>
    </details>
  {/if}
</section>

<style>
  .status-page {
    --status-color: var(--mod-muted);
    container: status / inline-size;
    padding: 0;
    border-top: 3px solid var(--status-color);
  }
  .status-page[data-tone='red'] {
    --status-color: var(--mod-red);
  }
  .status-page[data-tone='warn'] {
    --status-color: var(--mod-warning);
  }
  .status-page[data-tone='purple'] {
    --status-color: var(--mod-accent);
  }
  .status-heading {
    display: flex;
    align-items: stretch;
    min-width: 0;
    border-bottom: 1px solid var(--mod-border);
    background: var(--mod-card-2);
    font-size: 0.75rem;
  }
  .status-heading-copy {
    display: flex;
    flex: 1 1 0;
    flex-wrap: wrap;
    min-width: 0;
  }
  .status-indicator,
  .status-context {
    display: flex;
    align-items: center;
    gap: 8px;
    min-width: 0;
    padding: 10px var(--panel-padding);
    overflow-wrap: anywhere;
  }
  .status-indicator {
    color: color-mix(in srgb, var(--status-color) 65%, var(--mod-text));
    font-weight: 700;
  }
  .status-indicator :global(.icon) {
    width: 14px;
    height: 14px;
    flex-shrink: 0;
  }
  .status-context {
    border-inline-start: 1px solid var(--mod-border);
    color: var(--mod-muted);
  }
  .status-main {
    --status-inset: clamp(20px, 3cqi, 40px);
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    min-height: clamp(168px, 20cqi, 250px);
  }
  .status-copy {
    display: grid;
    align-content: center;
    gap: 12px;
    min-width: 0;
    padding: var(--status-inset);
  }
  h1 {
    font-size: clamp(1.5rem, 3cqi, 2.25rem);
    line-height: 1.2;
    letter-spacing: -0.035em;
    overflow-wrap: anywhere;
  }
  .status-support {
    color: var(--mod-muted);
    font-size: 0.875rem;
    line-height: 1.6;
    text-wrap: pretty;
  }
  .status-figure {
    display: grid;
    place-items: center;
    padding-inline-end: var(--status-inset);
  }
  img {
    display: block;
    width: clamp(84px, 12.5cqi, 160px);
    height: auto;
  }
  .recovery-message {
    display: flex;
    align-items: center;
    gap: 10px;
    min-width: 0;
    padding: 12px var(--panel-padding);
    border-top: 1px solid var(--mod-border);
    color: var(--mod-muted);
    font-size: 0.75rem;
  }
  .recovery-message :global(.icon) {
    flex-shrink: 0;
  }
  .status-actions {
    flex: 0 1 auto;
    border: 0;
    border-inline-start: 1px solid var(--mod-border);
  }
  .status-actions a {
    min-width: 88px;
  }
  .status-details {
    padding: 0;
    border-top: 1px solid var(--mod-border);
  }
  summary {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 12px var(--panel-padding);
    color: var(--mod-muted);
    font-size: 0.75rem;
    list-style: none;
  }
  summary::-webkit-details-marker {
    display: none;
  }
  summary :global(.icon:last-child) {
    margin-inline-start: auto;
    transition: transform 120ms;
  }
  details[open] summary :global(.icon:last-child) {
    transform: rotate(180deg);
  }
  summary:hover {
    color: var(--mod-text);
    background: var(--mod-card-2);
  }
  .status-detail-content {
    display: grid;
    gap: 10px;
    padding: var(--panel-padding);
    border-top: 1px solid var(--mod-border);
  }
  pre {
    margin: 0;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
    color: var(--mod-muted);
    font-size: 0.75rem;
    line-height: 1.7;
  }
  @container status (max-width: 40rem) {
    .status-heading:has(.status-actions > :nth-child(2)) {
      flex-wrap: wrap;
    }
    .status-heading:has(.status-actions > :nth-child(2)) .status-heading-copy {
      flex-basis: 100%;
    }
    .status-heading:has(.status-actions > :nth-child(2)) .status-actions {
      flex: 1 1 100%;
      border-inline-start: 0;
      border-top: 1px solid var(--mod-border);
    }
    .status-main {
      min-height: 0;
    }
    .status-copy {
      display: contents;
    }
    h1 {
      grid-column: 1;
      grid-row: 1;
      align-content: center;
      padding: 20px var(--panel-padding);
      border-bottom: 1px solid var(--mod-border);
    }
    .status-support {
      grid-column: 1 / -1;
      grid-row: 2;
      padding: var(--panel-padding);
    }
    .status-figure {
      grid-column: 2;
      grid-row: 1;
      padding: 12px var(--panel-padding) 12px 0;
      border-bottom: 1px solid var(--mod-border);
    }
    img {
      width: clamp(56px, 17cqi, 76px);
    }
  }
  @container status (max-width: 16rem) {
    .status-figure {
      display: none;
    }
    h1 {
      font-size: 1.375rem;
    }
  }
  @media (prefers-reduced-motion: reduce) {
    summary :global(.icon:last-child) {
      transition: none;
    }
  }
</style>
