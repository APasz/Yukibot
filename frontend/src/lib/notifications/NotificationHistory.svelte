<script lang="ts">
  import { onMount, tick, untrack } from 'svelte';
  import Dialog from '../Dialog.svelte';
  import Icon from '../Icon.svelte';
  import NotificationCard from './NotificationCard.svelte';
  import type { NotificationCenter } from './center';
  import { groupHistory, historyEntries, historyOrder } from './history';

  let { center }: { center: NotificationCenter } = $props();
  const headingId = $props.id();
  let now = $state(Date.now());
  const entries = $derived(historyEntries($center));
  const notifications = $derived([...entries.values()]);
  let order = $state(untrack(() => historyOrder(notifications)));
  let options = $state<HTMLDetailsElement>();
  let list: HTMLDivElement;
  const rows = $derived(
    order.flatMap((id) => {
      const entry = entries.get(id);
      return entry ? [entry] : [];
    }),
  );
  const knownIds = $derived(new Set(order));
  const pending = $derived(notifications.filter(({ id }) => !knownIds.has(id)).length);
  const groups = $derived(groupHistory(rows, now));
  const hasActive = $derived($center.visible.length > 0 || $center.queued > 0);

  $effect(() => {
    // An empty panel can display its first arrival immediately without moving existing rows.
    if (!rows.length && notifications.length) order = historyOrder(notifications);
  });

  onMount(() => {
    const refreshTime = (): void => {
      if (!document.hidden) now = Date.now();
    };
    const timer = window.setInterval(refreshTime, 60_000);
    document.addEventListener('visibilitychange', refreshTime);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', refreshTime);
    };
  });

  async function showNew(): Promise<void> {
    order = historyOrder(notifications);
    await tick();
    list.parentElement?.scrollTo({ top: 0 });
    list.focus({ preventScroll: true });
  }

  async function bulkAction(action: 'clear' | 'dismiss'): Promise<void> {
    const trigger = options?.querySelector('summary');
    const close = options
      ?.closest('dialog')
      ?.querySelector<HTMLButtonElement>('[aria-label="Close dialog"]');
    if (options) options.open = false;
    if (action === 'clear') center.clearHistory();
    else center.dismissAll();
    await tick();
    if (trigger?.isConnected) trigger.focus();
    else close?.focus();
  }
</script>

<svelte:window
  onpointerdown={(event) => {
    if (options?.open && event.target instanceof Node && !options.contains(event.target))
      options.open = false;
  }}
  onkeydown={(event) => {
    if (
      event.key === 'Escape' &&
      options?.open &&
      event.target instanceof Node &&
      options.closest('dialog')?.contains(event.target)
    ) {
      event.preventDefault();
      options.open = false;
      options.querySelector('summary')?.focus();
    }
  }}
/>

<Dialog
  title="Notification history"
  layout="drawer"
  closeOnBackdrop
  onclose={() => center.closeHistory()}
>
  {#snippet headerActions()}
    {#if $center.has_archived || $center.storage_error || hasActive}
      <details class="history-options" bind:this={options}>
        <summary data-menu-side="south" aria-label="History options" title="History options"
          ><Icon name="more" /></summary
        >
        <div class="options-list">
          {#if $center.has_archived || $center.storage_error}<button
              type="button"
              onclick={() => bulkAction('clear')}>Clear past notifications</button
            >{/if}
          {#if hasActive}<button type="button" onclick={() => bulkAction('dismiss')}
              >Dismiss all toasts</button
            >{/if}
        </div>
      </details>
    {/if}
  {/snippet}
  {#if $center.storage_error}<p class="notice error" role="alert">
      History could not be saved or restored: {$center.storage_error}
    </p>{/if}
  <div class="new-notifications" aria-live="polite" aria-atomic="true">
    {#if pending && rows.length}
      <button type="button" onclick={showNew}
        >{pending} new {pending === 1 ? 'notification' : 'notifications'}</button
      >
    {/if}
  </div>
  <div
    class="history-list"
    bind:this={list}
    tabindex="-1"
    aria-label="Notification history entries"
  >
    {#each groups as group (group.key)}
      <section aria-labelledby={`${headingId}-${group.key}`}>
        <h3 id={`${headingId}-${group.key}`}>{group.label}</h3>
        {#each group.notifications as notification (notification.id)}
          <NotificationCard {center} {notification} {now} history />
        {/each}
      </section>
    {:else}
      <div class="empty-state">
        <Icon name="history" />
        <p>No notifications yet</p>
        <p class="muted">Updates will appear here as you use Yukibot.</p>
      </div>
    {/each}
  </div>
</Dialog>

<style>
  .history-options {
    position: relative;
    padding: 0;
    border: 0;
  }
  .history-options > summary {
    display: flex;
    align-items: center;
    justify-content: center;
    width: 44px;
    height: 44px;
    padding: 0;
    color: var(--mod-muted);
    cursor: pointer;
    list-style: none;
  }
  .history-options > summary::-webkit-details-marker {
    display: none;
  }
  .options-list {
    position: absolute;
    z-index: 1;
    right: 0;
    top: 100%;
    width: max-content;
    max-width: 240px;
    padding: 4px;
    background: var(--mod-card-2);
    border: 1px solid var(--mod-border-hot);
    box-shadow: 0 8px 24px #0006;
  }
  .options-list button {
    display: block;
    width: 100%;
    min-height: 44px;
    padding: 8px 12px;
    border: 0;
    background: transparent;
    text-align: start;
    font-size: 0.75rem;
  }
  .history-list {
    outline: none;
  }
  h3 {
    margin: 12px 0 0;
    color: var(--mod-muted);
    font-size: 0.68rem;
    font-weight: 500;
  }
  section:first-child h3 {
    margin-top: 0;
  }
  .new-notifications {
    position: sticky;
    top: 0;
    z-index: 1;
    height: 0;
  }
  .new-notifications button {
    position: absolute;
    top: 0;
    left: 50%;
    transform: translateX(-50%);
    width: max-content;
    max-width: 100%;
    min-height: 36px;
    font-size: 0.75rem;
    background: var(--mod-card-2);
    box-shadow: 0 4px 16px #0006;
  }
  .notice {
    margin-bottom: 12px;
  }
  .empty-state {
    display: grid;
    justify-items: center;
    gap: 10px;
    padding: 64px 8px;
    text-align: center;
    font-size: 0.8rem;
  }
  .empty-state > :global(.icon) {
    width: 28px;
    height: 28px;
    margin-bottom: 6px;
    color: var(--mod-muted);
  }
  .empty-state .muted {
    max-width: 28ch;
    font-size: 0.75rem;
  }
</style>
