<script lang="ts">
  let {
    dirty,
    saving = false,
    loading = false,
    message = '',
  }: {
    dirty: boolean;
    saving?: boolean;
    loading?: boolean;
    message?: '' | 'Saved' | 'Enabled' | 'Unavailable';
  } = $props();

  const text = $derived.by(() => {
    if (saving) return 'Saving…';
    if (loading) return 'Loading…';
    return dirty ? 'Unsaved changes' : message;
  });
</script>

<span class="muted" role="status">{text}</span>

<style>
  span {
    flex: 0 0 10em;
    align-self: center;
    padding-inline-end: 14px;
    font-size: 0.75rem;
    text-align: end;
  }
</style>
