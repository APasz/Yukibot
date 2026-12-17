<script lang="ts">
  import Dialog from '../Dialog.svelte';
  import NotificationCard from './NotificationCard.svelte';
  import type { NotificationCenter } from './center';

  let { center }: { center: NotificationCenter } = $props();
</script>

<Dialog title="Notification history" onclose={() => center.closeHistory()}>
  <div class="history-controls">
    <p class="muted">Recent notifications from this account and browser tab.</p>
    <button
      onclick={() => center.clearHistory()}
      disabled={!$center.storage_error && !$center.has_archived}>Clear history</button
    >
    <button
      onclick={() => center.dismissAll()}
      disabled={!$center.visible.length && !$center.queued}>Dismiss active</button
    >
  </div>
  {#if $center.storage_error}<p class="notice error" role="alert">
      History could not be saved or restored: {$center.storage_error}
    </p>{/if}
  <div class="history-list">
    {#each $center.history as notification (notification.id)}<NotificationCard
        {center}
        {notification}
        history
      />
    {:else}<p class="empty-state">No recent notifications.</p>{/each}
  </div>
</Dialog>

<style>
  .history-controls {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 12px;
    margin-bottom: 16px;
  }
  .history-controls p {
    flex-basis: 100%;
  }
  .history-list {
    display: grid;
    gap: 8px;
  }
  .notice {
    margin-bottom: 12px;
  }
</style>
