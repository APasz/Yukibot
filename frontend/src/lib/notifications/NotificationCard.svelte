<script lang="ts" module>
  import type { IconName } from '../Icon.svelte';
  import type { Tone, OperationNotification } from './contracts';

  const percentage = new Intl.NumberFormat('en-AU', { style: 'percent', roundingMode: 'trunc' });
  const icons: Record<Tone, IconName> = {
    positive: 'check',
    negative: 'alert',
    warning: 'alert',
    info: 'activity',
    ongoing: 'spinner',
  };
  const toneLabels: Record<Tone, string> = {
    positive: 'Completed',
    negative: 'Error',
    warning: 'Warning',
    info: 'Notice',
    ongoing: 'In progress',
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
  import { prefersReducedMotion } from 'svelte/motion';
  import { SvelteSet } from 'svelte/reactivity';
  import { fly, fade, slide } from 'svelte/transition';
  import Icon from '../Icon.svelte';
  import { bytes } from '../metrics';
  import { messagePreview, notificationTone } from './contracts';
  import type { NotificationCenter, NotificationView } from './center';
  import { historyDateFormat, historyTime } from './history';
  import { notificationMotion } from './motion';

  let {
    notification,
    center,
    enterFromTop = false,
    history = false,
    now = Date.now(),
    content,
  }: {
    notification: NotificationView;
    center: NotificationCenter;
    enterFromTop?: boolean;
    history?: boolean;
    now?: number;
    content?: Snippet<[NotificationView]>;
  } = $props();
  const data = $derived(notification.notification);
  const tone = $derived(notificationTone(data));
  const updatedMs = $derived(notification.updated_at_ms);
  const updatedAt = $derived(new Date(updatedMs));
  const receivedAt = $derived(new Date(notification.created_at_ms));
  const countdown = $derived(notification.countdown);
  const message = $derived($countdown?.message ?? data.message);
  const preview = $derived(history ? messagePreview(message) : message);
  const railDuration = $derived(countdown?.durationMs ?? notification.presentation.timeout_ms);
  // Sample once per animation so an update to the text doesn't restart the rail.
  const railRemaining = $derived(
    countdown && !prefersReducedMotion.current ? countdown.remainingMs : notification.remaining_ms,
  );
  const firstTurn = new SvelteSet<string>();
  function actionBusy(id: string): boolean {
    return notification.busy_actions.includes(id) || firstTurn.has(id);
  }

  const actions = $derived(
    history
      ? data.actions.filter(
          (action) =>
            action.kind === 'link' ||
            notification.available_actions.includes(action.id) ||
            actionBusy(action.id),
        )
      : data.actions,
  );
  const unavailableActions = $derived(actions.length < data.actions.length);
  const context = $derived([data.context.node, data.context.app].filter(Boolean).join(' / '));
  const operation = $derived(data.kind === 'operation' ? data : null);
  const toneLabel = $derived(operation ? operationLabels[operation.phase] : toneLabels[tone]);
  const running = $derived(operation?.phase === 'running');
  const activeOperation = $derived(running && notification.status === 'active');
  const consoleVariant = $derived(notification.presentation.variant === 'console');
  const toast = $derived(!history && !content);
  const hasHeading = $derived(!history && (consoleVariant || toast));
  const progress = $derived(!content && running ? operation?.progress : null);
  const progressRail = $derived(
    !!progress && !history && notification.presentation.timeout_ms === 0,
  );
  const file = $derived(progress?.kind === 'bytes' ? progress : null);
  const fraction = $derived(
    progress?.kind === 'determinate'
      ? progress.value
      : file?.total
        ? file.transferred / file.total
        : null,
  );
  const dismissible = $derived(
    (!history || notification.status === 'active') && notification.presentation.dismissible,
  );

  function remainingTurn(element: HTMLElement): number {
    let remaining = 0;
    for (const icon of element.querySelectorAll('.busy .icon')) {
      for (const animation of icon.getAnimations()) {
        const duration = animation.effect?.getTiming().duration;
        if (animation.playState === 'running' && typeof duration === 'number')
          remaining = Math.max(remaining, duration - Number(animation.currentTime));
      }
    }
    return remaining;
  }

  function trackTurn(button: HTMLButtonElement, id: string) {
    const remaining = prefersReducedMotion.current ? 0 : remainingTurn(button);
    if (!remaining) {
      firstTurn.delete(id);
      return;
    }
    // A cancelled or suspended animation might never dispatch an iteration event.
    const timeout = setTimeout(() => firstTurn.delete(id), remaining + notificationMotion.exit);
    return () => clearTimeout(timeout);
  }

  function leave(card: HTMLElement) {
    if (history || prefersReducedMotion.current) return { duration: 0 };
    // A successful read can remove its toast before the first frame of the spinner.
    const delay = firstTurn.size ? remainingTurn(card) : 0;
    return fade(card, { delay, duration: notificationMotion.exit });
  }

  function focusLeft(event: FocusEvent): void {
    if (history || !(event.currentTarget instanceof HTMLElement)) return;
    if (
      !(event.relatedTarget instanceof Node) ||
      !event.currentTarget.contains(event.relatedTarget)
    )
      center.pause(notification.id, 'focus', false);
  }
</script>

{#snippet toneIcon()}
  <span class="tone-icon" class:running={activeOperation} role="img" aria-label={toneLabel}>
    <Icon name={icons[tone]} />
  </span>
{/snippet}

{#snippet progressBar()}
  {@const label = file && data.title ? data.title : 'Operation progress'}
  {#if fraction !== null}
    <progress max="1" value={fraction} aria-label={label}></progress>
  {:else}
    <div
      class="indeterminate-progress"
      class:running={activeOperation}
      role="progressbar"
      aria-label={label}
    ></div>
  {/if}
{/snippet}

{#snippet actionControls()}
  {#each actions as action (action.id)}
    {#if action.kind === 'link'}
      <a
        href={action.url}
        target={action.new_tab ? '_blank' : undefined}
        rel={action.new_tab ? 'noopener noreferrer' : undefined}>{action.label}</a
      >
    {:else}
      {@const busy = actionBusy(action.id)}
      {@const available = notification.available_actions.includes(action.id)}
      <button
        type="button"
        class:busy
        disabled={!available || busy}
        aria-busy={busy}
        data-tooltip={!available ? 'This action is no longer available.' : undefined}
        {@attach firstTurn.has(action.id) ? (button) => trackTurn(button, action.id) : undefined}
        onanimationiteration={() => firstTurn.delete(action.id)}
        onclick={() => {
          if (!prefersReducedMotion.current) firstTurn.add(action.id);
          void center.invoke(notification.id, action.id).catch(() => {
            /* The card displays the action failure. */
          });
        }}
        >{#if busy}<Icon name="spinner" />{/if}{action.label}</button
      >
    {/if}
  {/each}
{/snippet}

{#snippet dismissControl()}
  <button
    class="dismiss"
    type="button"
    aria-label="Dismiss notification"
    onclick={(event) => {
      firstTurn.clear();
      if (history) event.currentTarget.closest('article')?.focus();
      center.dismiss(notification.id);
    }}><Icon name="close" /></button
  >
{/snippet}

<article
  class="notification-card"
  class:history
  class:toast
  class:comfortable={notification.presentation.density === 'comfortable'}
  data-tone={tone}
  data-variant={notification.presentation.variant}
  data-color={notification.presentation.color}
  data-notification-id={notification.id}
  aria-label={data.title ?? 'Notification'}
  tabindex="-1"
  in:fly={{
    y: 10 * (enterFromTop ? -1 : 1),
    duration: history || prefersReducedMotion.current ? 0 : notificationMotion.enter,
  }}
  out:leave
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
  {#if history}
    {@render toneIcon()}
  {:else}
    <div class="notification-rail">
      {#if railDuration > 0}
        {#key countdown ?? `${notification.update_sequence}:${notification.remaining_ms}`}
          <span
            class="timeout"
            style:--remaining={railRemaining / railDuration}
            style:--remaining-step={$countdown ? $countdown.remainingMs / railDuration : undefined}
            style:animation-duration={`${railRemaining}ms`}
            style:animation-play-state={notification.paused ? 'paused' : 'running'}
          ></span>
        {/key}
      {:else if progressRail}
        {@render progressBar()}
      {:else}<span class="persistent-rail"></span>{/if}
    </div>
    {#if hasHeading}
      <header
        class="notification-heading"
        class:notification-chrome={consoleVariant}
        transition:slide={{
          duration: prefersReducedMotion.current ? 0 : notificationMotion.reflow,
        }}
      >
        <div class="notification-class">
          {@render toneIcon()}
          {#if toast}
            <div class="notification-title">
              {#if data.title}
                <strong>{data.title}</strong>
              {:else}
                <p class="message">{preview}</p>
              {/if}
              {#if context}<span class="classification">{context}</span>{/if}
            </div>
          {:else}
            <span class="classification">{context || toneLabel}</span>
          {/if}
          {#if notification.occurrences > 1}<span class="occurrences"
              >×{notification.occurrences}</span
            >{/if}
        </div>
        {#if actions.length || dismissible}
          <div class="notification-actions action-group" class:multiple={actions.length > 1}>
            {@render actionControls()}
            {#if dismissible}{@render dismissControl()}{/if}
          </div>
        {/if}
      </header>
    {/if}
  {/if}
  <div class="notification-body">
    {#if content}
      {@render content(notification)}
    {:else}
      {#if history}
        {#if context}<p class="notification-context">{context}</p>{/if}
        {#if data.title}<strong>{data.title}</strong>{/if}
      {/if}
      {#if history || data.title || file || fraction !== null}
        <div class="readout">
          {#if history || data.title}<p class="message">{preview}</p>{/if}
          {#if file}
            <span class="bytes"
              >{bytes(file.transferred)}{file.total ? ' / ' + bytes(file.total) : ''}</span
            >
          {/if}
          {#if fraction !== null}<span class="percent">{percentage.format(fraction)}</span>{/if}
        </div>
      {/if}
      {#if history && running && !activeOperation}
        <span class="phase">In progress at last update</span>
      {/if}
      {#if progress && !progressRail}{@render progressBar()}{/if}
      {#if data.details && !history}<details>
          <summary>Details</summary>
          <pre>{data.details}</pre>
        </details>{/if}
    {/if}
    {#if notification.occurrences > 1 && !hasHeading}
      <span class="occurrences">×{notification.occurrences}</span>
    {/if}
    {#if history && actions.length}
      <div class="notification-actions">{@render actionControls()}</div>
    {/if}
    {#if notification.action_error}<p class="action-error" role="alert">
        {notification.action_error}
      </p>{/if}
    {#if history}
      <details class="history-details">
        <summary
          ><time
            datetime={receivedAt.toISOString()}
            data-tooltip={historyDateFormat.format(receivedAt)}
            >{historyTime(notification.created_at_ms, now)}</time
          ><span class="details-label">Details</span></summary
        >
        <div class="history-detail-body">
          {#if preview !== message}<p class="message">{message}</p>{/if}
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
  {#if history && dismissible}{@render dismissControl()}{/if}
</article>

<style>
  .notification-card {
    --cell-padding: var(--notification-padding, 8px 12px);
    --notification-tone: var(--notification-accent, var(--mod-accent));
    --notification-surface: var(
      --notification-background,
      color-mix(in srgb, var(--mod-card-2) 95%, var(--mod-text))
    );
    --notification-tone-text: color-mix(in srgb, var(--notification-tone) 36%, var(--mod-text));
    position: relative;
    min-width: 0;
    color: var(--mod-text);
    background: var(--notification-surface);
    border: 1px solid var(--mod-border-hot);
    border-top: 0;
    border-radius: var(--notification-radius, 0);
    box-shadow: 0 8px 24px #0006;
    font-size: 0.8rem;
    overflow-wrap: anywhere;
    pointer-events: var(--notification-pointer-events, auto);
  }
  .comfortable {
    --cell-padding: var(--notification-padding, 11px 14px);
  }
  .notification-card[data-color='semantic'][data-tone='positive'] {
    --notification-tone: var(--mod-positive);
  }
  .notification-card[data-color='semantic'][data-tone='negative'] {
    --notification-tone: var(--mod-negative);
  }
  .notification-card[data-color='semantic'][data-tone='warning'] {
    --notification-tone: var(--mod-warning);
  }
  .notification-card[data-color='semantic'][data-tone='info'] {
    --notification-tone: var(--mod-info);
  }
  .notification-rail,
  progress,
  .indeterminate-progress {
    background: color-mix(in srgb, var(--notification-tone) 16%, var(--notification-surface));
  }
  .notification-rail {
    height: 2px;
    position: relative;
    border-radius: var(--notification-radius, 0) var(--notification-radius, 0) 0 0;
    overflow: hidden;
  }
  [data-variant='console'] .notification-rail {
    height: var(--notification-console-rail-height, 5px);
  }
  .timeout,
  .persistent-rail {
    position: absolute;
    inset: 0;
    background: var(--notification-tone);
  }
  .timeout {
    transform-origin: left;
    animation: countdown linear forwards;
  }
  .notification-heading {
    display: flex;
    flex-wrap: wrap;
    align-items: stretch;
  }
  .notification-chrome {
    background: color-mix(in srgb, var(--notification-tone) 6%, var(--notification-surface));
  }
  .notification-chrome + .notification-body:not(:empty) {
    border-top: 1px solid var(--mod-border-hot);
  }
  .notification-class {
    display: flex;
    align-items: center;
    gap: 10px;
    flex: 1 1 9rem;
    min-width: 0;
    padding: var(--cell-padding);
  }
  .classification {
    min-width: 0;
    color: var(--mod-muted);
    font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
    font-size: 0.65rem;
    letter-spacing: 0.035em;
  }
  .notification-title {
    display: grid;
    min-width: 0;
    gap: 2px;
    white-space: pre-wrap;
  }
  .notification-title .message {
    color: var(--mod-text);
  }
  .toast[data-variant='status'] {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
  }
  .toast[data-variant='status'] .notification-rail {
    width: 100%;
  }
  .toast[data-variant='status'] .notification-heading {
    flex: 1 1 10rem;
    min-width: 0;
  }
  .notification-actions.action-group {
    flex: 0 1 auto;
    border: 0;
  }
  @container (width < 400px) {
    .notification-actions.multiple {
      flex-basis: 100%;
      border-top: 1px solid var(--mod-border-hot);
    }
    .notification-chrome .notification-actions.multiple > :first-child {
      border-inline-start: 0;
    }
  }
  .tone-icon {
    display: flex;
    flex-shrink: 0;
    color: var(--notification-tone-text);
  }
  .tone-icon :global(.icon) {
    width: 17px;
    height: 17px;
  }
  .running :global(.icon),
  .busy :global(.icon) {
    animation: spin 1s linear infinite;
  }
  .notification-body {
    min-width: 0;
    display: grid;
    gap: 6px;
    padding: var(--notification-padding, 14px 16px 18px);
  }
  .comfortable .notification-body {
    padding: var(--notification-padding, 18px 20px 22px);
  }
  .message {
    color: var(--mod-muted);
    white-space: pre-wrap;
  }
  .notification-context,
  .phase,
  .occurrences {
    color: var(--mod-muted);
    font-size: 0.68rem;
  }
  .notification-actions {
    display: flex;
    align-items: stretch;
    justify-content: flex-end;
    flex: 1 1 auto;
    flex-wrap: wrap;
    max-width: 100%;
    margin-inline-start: auto;
  }
  .notification-actions button,
  .notification-actions a {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: 6px;
    flex: 1 1 auto;
    min-width: 0;
    max-width: 100%;
    min-height: 36px;
    padding: 7px 12px;
    border: 0;
    border-radius: 0;
    background: transparent;
    color: var(--notification-tone-text);
    font-size: 0.75rem;
    font-weight: 500;
    text-decoration: none;
    white-space: normal;
    text-align: start;
    overflow-wrap: anywhere;
    transition: background var(--mod-motion-fast) ease;
  }
  .notification-chrome .notification-actions.action-group > :is(button, a) {
    border-inline-start: 1px solid var(--mod-border-hot);
  }
  .notification-actions button:hover:enabled,
  .notification-actions a:hover {
    background: color-mix(in srgb, var(--notification-tone) 14%, var(--notification-surface));
    color: var(--mod-text);
  }
  .notification-actions :focus-visible {
    outline-offset: -3px;
  }
  .dismiss {
    flex-shrink: 0;
    width: 36px;
    min-height: 36px;
    padding: 8px;
    border: 0;
    background: transparent;
    color: var(--mod-muted);
  }
  .notification-actions .dismiss {
    flex: 0 0 36px;
    color: var(--mod-muted);
  }
  .dismiss :global(.icon) {
    width: 16px;
    height: 16px;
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
  .toast .notification-body {
    gap: 0;
    padding: 0;
    font-size: 0.75rem;
  }
  .readout {
    display: flex;
    flex-wrap: wrap;
    gap: 4px 12px;
  }
  .readout .message {
    flex: 1 1 auto;
  }
  .toast .readout {
    gap: 0;
  }
  .toast .readout > *,
  .toast details,
  .toast .action-error {
    padding: var(--cell-padding);
  }
  .toast .notification-body > * + :is(details, .action-error) {
    border-top: 1px solid var(--mod-border);
  }
  .toast .readout > * + * {
    border-inline-start: 1px solid var(--mod-border);
  }
  .bytes,
  .percent {
    font-variant-numeric: tabular-nums;
  }
  .percent {
    min-width: 4.75em;
    margin-inline-start: auto;
    text-align: end;
    color: var(--notification-tone-text);
    font-weight: 600;
  }
  @container (width < 360px) {
    .toast .readout:has(.bytes) > * {
      padding-inline: 8px;
    }
  }
  progress,
  .indeterminate-progress {
    display: block;
    width: 100%;
    min-width: 0;
    height: 4px;
  }
  .notification-rail :is(progress, .indeterminate-progress) {
    height: 100%;
  }
  progress {
    appearance: none;
    border: 0;
    accent-color: var(--notification-tone);
  }
  progress::-webkit-progress-bar {
    background: transparent;
  }
  progress::-webkit-progress-value {
    background: var(--notification-tone);
  }
  progress::-moz-progress-bar {
    background: var(--notification-tone);
  }
  .indeterminate-progress {
    overflow: hidden;
  }
  .indeterminate-progress::after {
    content: '';
    display: block;
    height: 100%;
    background: var(--notification-tone);
    transform-origin: left;
    transform: translateX(35%) scaleX(0.3);
  }
  .indeterminate-progress.running::after {
    animation: indeterminate 1s ease-in-out infinite alternate;
  }
  .history {
    display: flex;
    align-items: start;
    padding: 14px 0;
    gap: 10px;
    border: 0;
    border-bottom: 1px solid var(--mod-border);
    background: transparent;
    box-shadow: none;
    border-radius: 0;
  }
  .history .notification-body {
    flex: 1;
    gap: 4px;
    padding: 0;
  }
  .history .tone-icon {
    padding-top: 2px;
  }
  .history .notification-actions {
    justify-content: flex-start;
    margin: 0;
    gap: 6px 12px;
  }
  .history .notification-actions button,
  .history .notification-actions a {
    flex: 0 1 auto;
    min-height: 32px;
    padding: 4px 0;
    text-decoration: underline;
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
  @keyframes indeterminate {
    from {
      transform: translateX(0) scaleX(0.3);
    }
    to {
      transform: translateX(70%) scaleX(0.3);
    }
  }
  @media (pointer: coarse) {
    .history-details summary,
    .dismiss,
    .notification-actions button,
    .notification-actions a {
      min-height: 44px;
    }
    .dismiss {
      width: 44px;
    }
    .notification-actions .dismiss {
      flex-basis: 44px;
    }
  }
  @media (prefers-reduced-motion: reduce) {
    .running :global(.icon),
    .busy :global(.icon),
    .indeterminate-progress.running::after,
    .timeout {
      animation: none;
    }
    .timeout {
      transform: scaleX(var(--remaining-step, var(--remaining)));
    }
    .notification-actions button,
    .notification-actions a {
      transition: none;
    }
  }
</style>
