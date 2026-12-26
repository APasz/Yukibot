<script lang="ts">
  import type { PreviewResult } from './chat-preview';

  let { result, groupMessages }: { result?: PreviewResult; groupMessages: boolean } = $props();
  let open = $state(false);

  const reasons = {
    first: 'First event in the timeline.',
    notice: 'A notice separates these messages.',
    embed: 'An embed separates these messages.',
    system: 'A system author separates these messages.',
    author: 'The author changed.',
    source: 'The source changed.',
    time: 'The time gap is outside the grouping window.',
    grouped: 'Same author and source, within the grouping window.',
  } satisfies Record<PreviewResult['grouping'], string>;
</script>

<details bind:open>
  <summary>Event inspector</summary>
  {#if open && result}
    {@const { message, grouping, event_json } = result}
    <div class="inspection">
      <p>
        <strong>{groupMessages && message.group_with_previous ? 'Grouped' : 'Separate'}</strong>
        {#if !groupMessages}Grouping is off.
        {/if}{reasons[grouping]}
      </p>
      <p>
        <strong>Badges</strong>
        {#each message.badges as badge}
          <span>{badge.text} ({badge.tone})</span>
        {:else}
          None
        {/each}
      </p>
      <h3>Message HTML</h3>
      <pre>{message.html || 'No body'}</pre>
      {#if message.reference}
        <h3>Reference HTML</h3>
        <pre>{message.reference.html}</pre>
      {/if}
      <h3>Event JSON</h3>
      <pre>{event_json}</pre>
    </div>
  {:else if open}
    <p class="inspection">No rendered event selected.</p>
  {/if}
</details>

<style>
  details {
    padding: 0;
  }
  summary {
    padding: 0.85rem;
  }
  .inspection {
    display: grid;
    padding: 0 0.85rem 0.85rem;
    gap: 0.6rem;
    overflow-wrap: anywhere;
    font-size: 0.82rem;
  }
  h3,
  p,
  pre {
    margin: 0;
  }
  strong,
  span {
    margin-right: 0.5rem;
  }
  pre {
    max-height: 16rem;
    overflow: auto;
    background: var(--mod-bg);
    padding: 0.65rem;
    white-space: pre-wrap;
  }
</style>
