<script lang="ts" module>
  import type { IconName } from '../Icon.svelte';
  import type { Tone, OperationNotification } from './contracts';
  const icons: Record<Tone, IconName> = {
    positive: 'check',
    negative: 'alert',
    warning: 'alert',
    info: 'activity',
    ongoing: 'spinner',
  };
  const operationLabels: Record<OperationNotification['phase'], string> = {
    running: 'In progress',
    succeeded: 'Completed',
    failed: 'Failed',
    cancelled: 'Cancelled',
  };
</script>

<script lang="ts">
  import type { Snippet } from 'svelte';
  import Icon from '../Icon.svelte';
  import { notificationTone } from './contracts';
  import type { NotificationCenter, NotificationView } from './center';
  import { historyDateFormat, historyMessage, historyTime } from './history';

  let {
    notification,
    center,
    history = false,
    now = Date.now(),
    content,
  }: {
    notification: NotificationView;
    center: NotificationCenter;
    history?: boolean;
    now?: number;
    content?: Snippet<[NotificationView]>;
  } = $props();
  const data = $derived(notification.notification);
  const tone = $derived(notificationTone(data));
  const updatedMs = $derived(notification.updated_at_ms);
  const updatedAt = $derived(new Date(updatedMs));
  const receivedAt = $derived(new Date(notification.created_at_ms));
  const preview = $derived(history ? historyMessage(data.message) : data.message);
  const actions = $derived(
    history
      ? data.actions.filter(
          (action) =>
            action.kind === 'link' ||
            notification.available_actions.includes(action.id) ||
            notification.busy_actions.includes(action.id),
        )
      : data.actions,
  );
  const unavailableActions = $derived(actions.length < data.actions.length);
  const context = $derived([data.context.node, data.context.app].filter(Boolean).join(' / '));
  const running = $derived(data.kind === 'operation' && data.phase === 'running');

  function focusLeft(event: FocusEvent): void {
    if (history || !(event.currentTarget instanceof HTMLElement)) return;
    if (
      !(event.relatedTarget instanceof Node) ||
      !event.currentTarget.contains(event.relatedTarget)
    )
      center.pause(notification.id, 'focus', false);
  }
</script>

<article
  class="notification-card"
  class:history
  class:comfortable={notification.presentation.density === 'comfortable'}
  data-tone={tone}
  data-notification-id={notification.id}
  aria-label={data.title ?? 'Notification'}
  tabindex="-1"
  onpointerenter={() => {
    if (!history) center.pause(notification.id, 'pointer', true);
  }}
  onpointerleave={() => {
    if (!history) center.pause(notification.id, 'pointer', false);
  }}
  onfocusin={() => {
    if (!history) center.pause(notification.id, 'focus', true);
  }}
  onfocusout={focusLeft}
>
  <span class="tone-icon" class:running><Icon name={icons[tone]} /></span>
  <div class="notification-body">
    {#if content}
      {@render content(notification)}
    {:else}
      {#if context}<p class="notification-context">{context}</p>{/if}
      {#if data.title}<strong>{data.title}</strong>{/if}
      <p class="message">{preview}</p>
      {#if data.kind === 'operation'}<span class="phase"
          >{history && running && notification.status !== 'active'
            ? 'In progress at last update'
            : operationLabels[data.phase]}</span
        >{/if}
      {#if running && data.kind === 'operation' && data.progress}
        {#if data.progress.kind === 'determinate'}
          <progress max="1" value={data.progress.value} aria-label="Operation progress"></progress>
        {:else}<progress aria-label="Operation progress"></progress>{/if}
      {/if}
      {#if data.details && !history}<details>
          <summary>Details</summary>
          <pre>{data.details}</pre>
        </details>{/if}
    {/if}
    {#if notification.occurrences > 1}<span class="occurrences">×{notification.occurrences}</span
      >{/if}
    {#if actions.length}
      <div class="notification-actions">
        {#each actions as action (action.id)}
          {#if action.kind === 'link'}
            <a
              href={action.url}
              target={action.new_tab ? '_blank' : undefined}
              rel={action.new_tab ? 'noopener noreferrer' : undefined}>{action.label}</a
            >
          {:else}
            <button
              type="button"
              disabled={!notification.available_actions.includes(action.id) ||
                notification.busy_actions.includes(action.id)}
              aria-busy={notification.busy_actions.includes(action.id)}
              title={!notification.available_actions.includes(action.id)
                ? 'This action is no longer available.'
                : undefined}
              onclick={() => {
                void center.invoke(notification.id, action.id).catch(() => {
                  /* The card displays the action failure. */
                });
              }}
              >{#if notification.busy_actions.includes(action.id)}<Icon
                  name="spinner"
                />{/if}{action.label}</button
            >
          {/if}
        {/each}
      </div>
    {/if}
    {#if notification.action_error}<p class="action-error" role="alert">
        {notification.action_error}
      </p>{/if}
    {#if history}
      <details class="history-details">
        <summary
          ><time datetime={receivedAt.toISOString()} title={historyDateFormat.format(receivedAt)}
            >{historyTime(notification.created_at_ms, now)}</time
          ><span class="details-label">Details</span></summary
        >
        <div class="history-detail-body">
          {#if preview !== data.message}<p class="message">{data.message}</p>{/if}
          {#if data.details}<pre>{data.details}</pre>{/if}
          <p>
            Received <time datetime={receivedAt.toISOString()}
              >{historyDateFormat.format(receivedAt)}</time
            >
          </p>
          {#if updatedMs !== notification.created_at_ms}<p>
              Last updated <time datetime={updatedAt.toISOString()}
                >{historyDateFormat.format(updatedAt)}</time
              >
            </p>{/if}
          {#if unavailableActions}<p>Some actions are no longer available.</p>{/if}
        </div>
      </details>
    {/if}
  </div>
  {#if (!history || notification.status === 'active') && notification.presentation.dismissible}
    <button
      class="dismiss"
      type="button"
      aria-label="Dismiss notification"
      onclick={(event) => {
        if (history) event.currentTarget.closest('article')?.focus();
        center.dismiss(notification.id);
      }}><Icon name="close" /></button
    >
  {/if}
  {#if !history && notification.presentation.timeout_ms > 0}
    {#key `${notification.updated_at_ms}:${notification.remaining_ms}`}
      <span
        class="timeout"
        aria-hidden="true"
        style={`--remaining: ${notification.remaining_ms / notification.presentation.timeout_ms}; animation-duration: ${notification.remaining_ms}ms; animation-play-state: ${notification.paused ? 'paused' : 'running'}`}
      ></span>
    {/key}
  {/if}
</article>

<style>
  .notification-card {
    position: relative;
    display: flex;
    align-items: start;
    gap: 10px;
    min-width: 0;
    padding: var(--notification-padding, 12px);
    color: var(--mod-text);
    background: var(--notification-background, var(--mod-card-2));
    border: 1px solid var(--mod-border-hot);
    border-left: 2px solid var(--notification-tone);
    border-radius: var(--notification-radius, 0);
    box-shadow: 0 8px 32px #0008;
    font-size: 0.8rem;
    pointer-events: auto;
    --notification-tone: var(--mod-info);
  }
  .notification-card[data-tone='positive'] {
    --notification-tone: var(--mod-positive);
  }
  .notification-card[data-tone='negative'] {
    --notification-tone: var(--mod-negative);
  }
  .notification-card[data-tone='warning'] {
    --notification-tone: var(--mod-warning);
  }
  .notification-card[data-tone='ongoing'] {
    --notification-tone: var(--mod-accent);
  }
  .comfortable {
    padding: var(--notification-padding, 18px);
    gap: 14px;
  }
  .tone-icon {
    display: flex;
    color: var(--notification-tone);
    padding-top: 2px;
  }
  .running :global(.icon) {
    animation: spin 1s linear infinite;
  }
  .notification-body {
    flex: 1;
    min-width: 0;
    display: grid;
    gap: 6px;
  }
  .message {
    white-space: pre-wrap;
  }
  .notification-context,
  .phase,
  .occurrences {
    color: var(--mod-muted);
    font-size: 0.68rem;
  }
  .dismiss {
    flex-shrink: 0;
    width: 28px;
    min-height: 28px;
    margin: -4px -4px 0 0;
    padding: 4px;
    border: 0;
    background: transparent;
    color: var(--mod-muted);
  }
  .notification-actions {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 6px 12px;
  }
  .notification-actions button,
  .notification-actions a {
    min-height: 32px;
    padding: 4px 0;
    border: 0;
    background: transparent;
    color: var(--mod-accent-text);
    font-size: 0.75rem;
    text-decoration: underline;
    white-space: normal;
    text-align: start;
  }
  .notification-actions a {
    display: inline-flex;
    align-items: center;
  }
  .action-error {
    color: var(--mod-negative-text);
  }
  details {
    border: 0;
    padding: 0;
    font-size: 0.72rem;
    color: var(--mod-muted);
  }
  pre {
    max-height: 160px;
    overflow: auto;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
    margin: 8px 0 0;
    font-size: 0.7rem;
  }
  progress {
    width: 100%;
    height: 4px;
    accent-color: var(--notification-tone);
  }
  .timeout {
    position: absolute;
    bottom: 0;
    left: 0;
    width: 100%;
    height: 2px;
    background: var(--notification-tone);
    opacity: 0.45;
    transform-origin: left;
    animation: countdown linear forwards;
  }
  .history {
    padding: 14px 0;
    gap: 10px;
    border: 0;
    border-bottom: 1px solid var(--mod-border);
    background: transparent;
    box-shadow: none;
    border-radius: 0;
    overflow-wrap: anywhere;
  }
  .history .notification-body {
    gap: 4px;
  }
  .history .tone-icon :global(.icon) {
    width: 16px;
    height: 16px;
  }
  .history .dismiss {
    margin-right: 0;
  }
  .history-details summary {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    min-height: 32px;
    cursor: pointer;
    list-style: none;
    font-size: 0.68rem;
  }
  .history-details summary::-webkit-details-marker {
    display: none;
  }
  .details-label::after {
    content: ' +';
  }
  .history-details[open] .details-label::after {
    content: ' −';
  }
  .history-detail-body {
    display: grid;
    gap: 8px;
    padding: 8px 0;
  }
  .history-detail-body pre {
    margin: 0;
  }
  @keyframes countdown {
    from {
      transform: scaleX(var(--remaining));
    }
    to {
      transform: scaleX(0);
    }
  }
  @keyframes spin {
    to {
      transform: rotate(360deg);
    }
  }
  @media (pointer: coarse) {
    .history-details summary {
      min-height: 44px;
    }
    .dismiss {
      min-width: 44px;
      min-height: 44px;
    }
    .notification-actions button,
    .notification-actions a {
      min-height: 44px;
    }
  }
  @media (prefers-reduced-motion: reduce) {
    .running :global(.icon),
    .timeout {
      animation: none;
    }
    .timeout {
      transform: scaleX(var(--remaining));
    }
  }
</style>
