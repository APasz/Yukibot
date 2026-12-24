<script lang="ts">
  import type { Snippet } from 'svelte';
  import Dialog from '../../Dialog.svelte';
  import Icon from '../../Icon.svelte';
  import UpdateProgress from '../../UpdateProgress.svelte';
  import type { Runtime, WorkspaceSnapshot } from '../model';
  import { recoveryMessage, type Review, type Target } from './model';
  import type { UpdateSession } from './session.svelte';
  import ReleasePicker from './ReleasePicker.svelte';
  import ReviewTarget from './ReviewTarget.svelte';
  import AttemptDetails from './AttemptDetails.svelte';

  let {
    session,
    runtime,
    unavailable,
    progress,
    node,
    pending,
    onstop,
    onback,
    onclose,
  }: {
    session: UpdateSession;
    runtime: Runtime;
    unavailable: boolean;
    progress: WorkspaceSnapshot['update'];
    node: string;
    pending: boolean;
    onstop: () => Promise<void>;
    onback?: () => void;
    onclose: () => void;
  } = $props();

  let review = $state.raw<Review>();
  let choice = $state.raw<{ revision: string; target: Target }>();
  let actionHeight = $state(0);
  const data = $derived(session.data);
  const step = $derived(session.report ? 2 : review ? 1 : 0);
  const blocked = $derived(pending || !session.canReview);
  function releases() {
    choice = undefined;
    review = undefined;
    session.refresh();
  }
</script>

{#snippet layout(content: Snippet, actions?: Snippet)}
  <div class="update-content">
    {#if step}
      <ol aria-label="Update steps">
        {#each ['Release', 'Review', 'Result'] as label, i}
          <li aria-current={step === i ? 'step' : undefined}>
            {#if i < step}<Icon name="check" />{:else}{i + 1}{/if}
            {label}
          </li>
        {/each}
      </ol>
    {/if}
    {#if data && !session.report}
      {#if data.info.recovery_required}
        <div class="message warning"><Icon name="alert" />{recoveryMessage}</div>
      {/if}
      {#if runtime.running}
        <div class="message warning">
          <Icon name="alert" /><span>Stop the server before updating or verifying.</span>
          {#if runtime.start_stop?.action === 'stop'}
            <button
              disabled={pending || unavailable || runtime.start_stop.disabled || session.submitting}
              onclick={onstop}>Stop server</button
            >
          {/if}
        </div>
      {:else if data.blocked}
        <div class="message warning" role="status"><Icon name="alert" />{data.blocked}</div>
      {/if}
    {/if}
    {@render content()}
  </div>
  {#if actions}
    <footer class="save-bar" bind:offsetHeight={actionHeight}>
      {@render actions()}
    </footer>
  {/if}
{/snippet}

<Dialog
  title="Game Update"
  layout="drawer"
  flush
  closeOnBackdrop
  closeLabel="Close game update"
  busy={session.submitting}
  {onclose}
  --drawer-width="574px"
  --dialog-body-overflow="clip"
  --notification-bottom-offset="{data ? actionHeight : 0}px"
  --notification-top-offset="52px"
>
  {#snippet headerStart()}
    {#if onback}
      <button
        class="properties"
        aria-label="Back to Properties"
        onclick={onback}
        disabled={session.submitting}
      >
        <Icon name="arrow-left" /><span>Properties</span>
      </button>
    {/if}
  {/snippet}
  {#snippet headerActions()}
    {#if session.retry && !unavailable}
      <button
        aria-label="Retry game update details"
        title="Retry game update details"
        onclick={session.retry}><Icon name="refresh" /></button
      >
    {/if}
    <strong
      class="status"
      class:running={runtime.running}
      class:warning={unavailable}
      class:negative={runtime.tone === 'red'}
    >
      {unavailable ? 'Offline' : runtime.status}
    </strong>
  {/snippet}
  <div class="update-page">
    {#if session.report && data?.attempt}
      {@const report = data}
      {@const attempt = data.attempt}
      {#snippet details()}
        <AttemptDetails
          data={report}
          {attempt}
          {node}
          {progress}
          onoutput={(open) => (session.outputOpen = open)}
        />
      {/snippet}
      {#snippet actions()}
        <span class="save-bar-status muted"
          >{attempt.state === 'running' ? `Running on ${node}` : ''}</span
        >
        <div class="save-bar-actions action-group">
          {#if attempt.state === 'running'}
            <button onclick={onclose}>Close view</button>
          {:else}
            <button onclick={releases} disabled={unavailable}
              ><Icon name="arrow-left" />Releases</button
            >
            <button class="primary" onclick={onclose}>Done</button>
          {/if}
        </div>
      {/snippet}
      {@render layout(details, actions)}
    {:else if !data || session.report}
      {#snippet loading()}
        {#if !unavailable && !session.failed}
          {#if progress}<UpdateProgress update={progress} />{/if}
          <p class="message muted" role="status">
            {#if session.report}
              Loading progress…
            {:else}
              <Icon name="spinner" spin />Checking releases…
            {/if}
          </p>
        {/if}
      {/snippet}
      {@render layout(loading)}
    {:else if review}
      <ReviewTarget
        {layout}
        {review}
        {data}
        {blocked}
        {session}
        onback={() => (review = undefined)}
        onrefresh={releases}
      />
    {:else}
      {#key data.revision}
        {@const revision = data.revision}
        <ReleasePicker
          {layout}
          {data}
          {blocked}
          {unavailable}
          onrefresh={releases}
          choice={choice?.revision === revision ? choice.target : undefined}
          onselect={(target) => (choice = { revision, target })}
          onreview={(target) => (review = target)}
        />
      {/key}
    {/if}
  </div>
</Dialog>

<style>
  .properties,
  .status,
  li {
    display: flex;
    gap: 7px;
    align-items: center;
    padding: 0 12px;
    font-size: 0.75rem;
    color: var(--mod-muted);
    border: 0;
    border-inline-end: 1px solid var(--mod-border);
  }
  .status::before {
    content: '';
    width: 6px;
    height: 6px;
    background: currentColor;
  }
  .status {
    border: 0;
    max-width: 40vw;
    overflow-wrap: anywhere;
  }
  .running,
  .update-page :global(.positive) {
    color: var(--mod-positive-text);
  }
  .negative,
  .update-page :global(.negative) {
    color: var(--mod-negative-text);
  }
  .warning,
  .update-page :global(.warning) {
    color: var(--mod-warning-text);
  }
  .update-page {
    --panel-padding: 12px;
    --panel-heading-space: 0;
    display: flex;
    flex-direction: column;
    height: 100%;
    padding-bottom: env(safe-area-inset-bottom);
    font-size: 0.8rem;
    overflow-wrap: anywhere;
  }
  .update-content {
    flex: 1;
    overflow-y: auto;
    scrollbar-gutter: stable both-edges;
    overscroll-behavior: contain;
    display: flex;
    flex-direction: column;
  }
  .update-content > :global(*) {
    flex-shrink: 0;
  }
  .save-bar {
    flex: none;
    position: static;
    border-width: 1px 0 0;
    box-shadow: none;
    font-size: 0.75rem;
  }
  .save-bar :global(button) {
    min-height: 44px;
  }
  .update-page :global(.primary) {
    color: var(--mod-accent-text);
    min-width: min(144px, 45vw);
  }
  .update-page :global(.panel-heading) {
    margin: 0;
  }
  .update-page :global(h3) {
    font-size: 1rem;
    margin: 0;
  }
  .update-page :global(.message) {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 12px;
    margin: 0;
    border-bottom: 1px solid var(--mod-border);
  }
  .message button {
    margin-left: auto;
    font-size: 0.75rem;
  }
  ol {
    display: grid;
    grid-template-columns: repeat(3, 1fr);
    padding: 0;
    margin: 0;
    border-bottom: 1px solid var(--mod-border);
  }
  li {
    font-weight: 700;
    min-height: 40px;
  }
  li[aria-current] {
    color: var(--mod-accent-text);
    background: var(--mod-accent-surface);
    box-shadow: inset 0 2px var(--mod-accent);
  }
  @media (max-width: 480px) {
    .properties {
      padding: 0 8px;
    }
    .properties span,
    .update-page :global(.save-bar-status) {
      display: none;
    }
    .update-page :global(.save-bar-actions) {
      width: 100%;
      border: 0;
    }
    .save-bar :global(button) {
      padding-inline: 6px;
    }
    .status {
      padding-inline: 6px;
    }
  }
</style>
