<script lang="ts">
  import { usePortalClock } from '../../portal-clock';
  import Icon from '../../Icon.svelte';
  import UpdateProgress from '../../UpdateProgress.svelte';
  import type { WorkspaceSnapshot } from '../model';
  import VersionPair from './VersionPair.svelte';
  import {
    attemptLabel,
    operationLabel,
    recoveryMessage,
    type Catalogue,
    type Attempt,
  } from './model';

  const clock = usePortalClock();
  let {
    data,
    attempt,
    history = false,
    node,
    progress,
    onoutput,
  }: {
    data: Catalogue;
    attempt: Attempt;
    history?: boolean;
    node?: string;
    progress?: WorkspaceSnapshot['update'];
    onoutput?: (open: boolean) => void;
  } = $props();
  const running = $derived(attempt.state === 'running');
  const failed = $derived(attempt.state === 'failed');
  let expanded = $derived(failed);
  const when = $derived(attempt.finished_at_unix_ms ?? attempt.started_at_unix_ms);
</script>

{#snippet headline()}
  <strong class:positive={attempt.state === 'succeeded'} class:negative={failed}
    >{attemptLabel(attempt)}</strong
  >
{/snippet}
{#snippet output()}
  {#if data.can_view_logs}
    <div class="output">
      <p>{attempt.summary}</p>
      {#if attempt.detail && attempt.detail !== attempt.summary}<p>{attempt.detail}</p>{/if}
      {#if attempt.log_lines.length}<pre>{attempt.log_lines.join('\n')}</pre>{/if}
    </div>
  {:else}
    <div class="message muted"><Icon name="lock" />Only Root can view update output.</div>
  {/if}
{/snippet}

{#if history}
  <details bind:open={expanded}>
    <summary>
      <Icon name="history" /><span class="muted">Last attempt</span>{@render headline()}
      {#if when}<time>{clock().compact(when)}</time>{/if}<Icon name="chevron-down" />
    </summary>
    {#if attempt.target_branch_id}<div class="message">
        <Icon name="branch" />{attempt.target_branch_id}
      </div>{/if}
    {#if expanded}{@render output()}{/if}
  </details>
{:else}
  <section>
    <h3><Icon name={running ? 'download' : failed ? 'alert' : 'check'} />{@render headline()}</h3>
    {#if attempt.target_branch_id}<span
        ><Icon name="branch" /><code>{attempt.target_branch_id}</code></span
      >{/if}
    {#if running}
      <UpdateProgress
        update={progress ?? {
          label: operationLabel(attempt.operation_kind),
          percent: attempt.progress_percent ?? null,
        }}
      />
      <p class="muted">You can close this view. The job will continue on {node}.</p>
    {:else if data.info.recovery_required}
      <p class="warning">{recoveryMessage}</p>
    {:else if when}
      <time>Finished {clock().compact(when)}</time>
    {/if}
  </section>
  {#if attempt.state === 'succeeded' && (attempt.previous_version || attempt.resulting_version)}
    <VersionPair
      result
      before={{ value: attempt.previous_version }}
      after={{ value: attempt.resulting_version }}
    />
  {/if}
  {#if data.can_view_logs}
    <details
      bind:open={expanded}
      ontoggle={(event) => {
        if (running) onoutput?.(event.currentTarget.open);
      }}
    >
      <summary
        ><Icon name="terminal" /><strong>{data.info.provider_label} output</strong><Icon
          name="chevron-down"
        /></summary
      >
      {#if expanded}{@render output()}{/if}
    </details>
  {:else}
    {@render output()}
  {/if}
{/if}

<style>
  section,
  .output {
    display: grid;
    gap: 12px;
    padding: 16px 12px;
  }
  p {
    margin: 0;
  }
  summary,
  h3,
  section > span {
    display: flex;
    align-items: center;
    gap: 8px;
  }
  summary {
    border-top: 1px solid var(--mod-border);
    min-height: 42px;
    padding: 8px 12px;
    cursor: pointer;
    font-size: 0.75rem;
  }
  summary:hover {
    background: var(--mod-card-2);
  }
  summary strong {
    flex: 1;
  }
  time {
    color: var(--mod-muted);
    font-variant-numeric: tabular-nums;
  }
  details[open] summary :global(svg:last-child) {
    transform: rotate(180deg);
  }
  .output {
    background: var(--mod-bg);
  }
  pre {
    margin: 0;
    max-height: 38dvh;
    overflow: auto;
    white-space: pre-wrap;
    font-size: 0.75rem;
    overscroll-behavior: contain;
  }
  @media (max-width: 440px) {
    summary time {
      display: none;
    }
  }
</style>
