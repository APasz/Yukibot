<script lang="ts">
  import { tick } from 'svelte';
  import type { Countdown } from './countdown';
  import { messagePreview, truncateMessage } from './contracts';
  import { retryNotices, type Retry } from './retry.svelte';
  import { useNotificationCenter } from './runtime';

  let {
    title,
    message,
    tone = 'negative',
    retry,
    retryLabel = 'Retry',
    busy = false,
    signIn,
  }: {
    title: string;
    tone?: 'negative' | 'warning';
    retryLabel?: string;
    busy?: boolean;
    signIn?: string;
  } & (
    { message: string; retry?: Retry } | { message: string | Countdown; retry?: never }
  ) = $props();

  const getCenter = useNotificationCenter();
  const center = $derived(getCenter());
  const feedback = retryNotices(getCenter, 'error');
  let id = $state<string>();
  const link = $derived(
    signIn
      ? { kind: 'link' as const, id: 'sign-in', label: 'Sign in', url: signIn, new_tab: true }
      : undefined,
  );

  function recover() {
    if (!busy) return retry?.();
  }

  $effect(() => {
    // A manual retry can fail with exactly the same message after dismissal.
    if (retry && busy) return;
    const full = typeof message === 'string' ? truncateMessage(message, 'details') : null;
    const preview = full === null ? message : messagePreview(full);
    const details = preview === full ? null : full;
    const content = { title, tone, details };
    if (retry && typeof preview === 'string') {
      feedback.show('request', preview, recover, {
        ...content,
        retryLabel,
        link,
        reopen: true,
      });
      id = feedback.id('request');
      return;
    }
    feedback.clear('request');
    const notice = center.notify({
      ...content,
      message: preview,
      actions: link ? [link] : [],
    });
    id = notice.id;
    return () => notice.dismiss();
  });

  const visible = $derived($center.visible.some((notice) => notice.id === id));
  $effect(() => {
    if (!retry || !visible || !id || busy) return;
    const target = CSS.escape(id);
    // A failed save can disable the focused button. Leave active editors alone.
    void tick().then(() => {
      if (document.activeElement === document.body)
        document
          .querySelector<HTMLButtonElement>(
            `.notification-stack [data-notification-id="${target}"] button[aria-busy]`,
          )
          ?.focus({ preventScroll: true });
    });
  });
</script>

<!-- Keep recovery available even if the notification was dismissed or queued. -->
{#if id && (retry || link) && !visible}
  {#if link}<a href={link.url} target="_blank" rel="noopener">{link.label}</a>{/if}
  {#if retry}<button type="button" disabled={busy} onclick={recover}>{retryLabel}</button>{/if}
{/if}
