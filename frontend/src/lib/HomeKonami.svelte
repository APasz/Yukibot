<script lang="ts">
  import Dialog from './Dialog.svelte';
  import HomeTraining from './HomeTraining.svelte';
  import Icon from './Icon.svelte';
  import { konamiCode } from './konami';
  import { NotificationCenter, NotificationHost } from './notifications';

  const code = konamiCode();
  const noticeMs = 1_500;
  const videoTitle = 'Mandatory training';
  let feedback = $state.raw<NotificationCenter>();
  let panel = $state<'closed' | 'video' | 'fallback'>('closed');
  const showingNotice = $derived(!!$feedback?.visible.length);

  function closePanel(): void {
    panel = 'closed';
  }

  function interrupt(): void {
    code.reset();
    if (showingNotice) {
      closePanel();
      feedback?.dismissAll();
    }
  }

  function keydown(event: KeyboardEvent): void {
    if (event.repeat) {
      // The submitting key can still be down when Close receives focus.
      if (event.key === 'Enter' && (panel !== 'closed' || showingNotice)) event.preventDefault();
      return;
    }
    if (event.key === 'Shift') return;
    if (event.key === 'Escape') return interrupt();
    if (
      panel !== 'closed' ||
      event.defaultPrevented ||
      event.isComposing ||
      event.ctrlKey ||
      event.metaKey ||
      event.altKey ||
      (event.target instanceof HTMLElement &&
        (event.target.isContentEditable ||
          event.target.closest('dialog, input, textarea, select, [role="textbox"]')))
    ) {
      code.reset();
      return;
    }
    const result = code.press(event.key, event.timeStamp);
    if (!result || document.querySelector('dialog[open]')) return;
    event.preventDefault();
    const unlocked = result === 'unlocked';
    if (unlocked) panel = 'video';
    // Keep both fake access notices out of the account's history and storage.
    feedback ??= new NotificationCenter({
      ownerId: null,
      settings: { position: 'top-center', history_limit: 1 },
    });
    feedback.notify({
      id: $feedback?.visible[0]?.id,
      message: unlocked ? 'Administrator mode unlocked' : 'Access attempt denied',
      tone: unlocked ? 'positive' : 'negative',
      presentation: { timeout_ms: noticeMs },
    });
  }
</script>

<svelte:window onkeydown={keydown} onblur={interrupt} onfocusin={interrupt} />

{#if feedback && showingNotice}
  <!-- A hover pause would also pause the reveal. -->
  <NotificationHost center={feedback} style="--notification-pointer-events: none" />
{/if}
{#if panel !== 'closed'}
  <Dialog
    title="Administrator Control Panel"
    deferOpen={showingNotice}
    flush={panel === 'video'}
    reserveNotifications
    onclose={closePanel}
  >
    {#snippet headerActions()}
      {#if panel === 'video'}
        <span class="node"><Icon name="server" />Yuki</span>
      {/if}
    {/snippet}
    {#if panel === 'fallback'}
      <div class="induction">
        <Icon name="crown" />
        <div>
          <h3>{videoTitle}</h3>
          <p role="status">This video is unavailable here. Watch it on YouTube.</p>
        </div>
      </div>
    {:else}
      <HomeTraining
        title={videoTitle}
        visible={!showingNotice}
        onunavailable={() => (panel = 'fallback')}
      />
    {/if}
    {#snippet footerActions()}
      {#if panel === 'fallback'}
        <a
          class="primary"
          href="https://www.youtube.com/watch?v=dQw4w9WgXcQ"
          target="_blank"
          rel="noopener noreferrer"
        >
          <Icon name="external" />Watch on YouTube
        </a>
      {/if}
      <button type="button" onclick={closePanel}>
        <Icon name="lock" />Revoke privileges
      </button>
    {/snippet}
  </Dialog>
{/if}

<style>
  .node {
    display: flex;
    align-items: center;
    gap: 6px;
    padding-inline: 12px;
    font:
      0.825rem ui-monospace,
      monospace;
    color: var(--mod-accent-text);
  }
  @container modal (max-width: 440px) {
    .node {
      display: none;
    }
  }
  .induction {
    display: flex;
    align-items: center;
    gap: var(--panel-padding);
    padding-block: 12px;
  }
  .induction > :global(.icon) {
    width: 36px;
    height: 36px;
    color: var(--mod-accent-text);
  }
  h3 {
    margin: 0;
    font-size: 1rem;
  }
  p {
    margin: 4px 0 0;
    color: var(--mod-muted);
    font-size: 0.875rem;
  }
  a.primary {
    background: var(--mod-accent-surface);
    color: var(--mod-accent-text);
    font-weight: 700;
  }
</style>
