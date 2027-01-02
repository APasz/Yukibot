<script lang="ts">
  import { untrack } from 'svelte';
  import { SvelteSet } from 'svelte/reactivity';
  import { observeFeedScroll } from './feed-scroll';
  import ChatAvatar from './ChatAvatar.svelte';
  import Icon from './Icon.svelte';
  import type { Message } from './chat';
  import { useNotificationCenter } from './notifications/runtime';
  import { observePopoverPosition, positionPanel } from './popover';
  import { portalClock, type DateTimePreferences } from './portal-clock';
  import { discordClock } from './time';

  let {
    messages,
    gameIcon,
    preferences,
    active = true,
    groupMessages = true,
    selectedId,
    onselect,
    onreply,
  }: {
    messages: readonly Message[];
    gameIcon: string | null;
    preferences: DateTimePreferences;
    active?: boolean;
    groupMessages?: boolean;
    selectedId?: string;
    onselect?: (id: string) => void;
    onreply?: (message: Message) => void;
  } = $props();

  const getCenter = useNotificationCenter();
  const clock = $derived(portalClock(preferences));
  const discord = $derived(discordClock(preferences.use_24_hour_time));
  let scroll = $state<HTMLDivElement>();
  let visible = $state(!document.hidden);
  const menuId = $props.id();
  let panel: HTMLDivElement;
  let menu = $state.raw<{ id: string; button: HTMLButtonElement }>();
  const selected = $derived(menu && messages.find((message) => message.id === menu?.id));
  const bottomTolerance = 40;
  let content = $state<HTMLDivElement>();
  let lastRead = $state<string | null>(null);
  const unread = $derived(
    lastRead === null ? 0 : messages.length - messages.findIndex(({ id }) => id === lastRead) - 1,
  );

  export function follow() {
    lastRead = null;
    if (active && visible && scroll) scroll.scrollTop = scroll.scrollHeight;
  }

  $effect(() => {
    if (!scroll || !content || !active || !visible || onselect) return;
    return observeFeedScroll(scroll, {
      content,
      bottomTolerance,
      following: () => lastRead === null,
      onFollow(following) {
        if (following) lastRead = null;
        else lastRead ??= messages.at(-1)?.id ?? null;
      },
    });
  });

  function isMessageBody(event: MouseEvent): boolean {
    return (
      event.target instanceof Element &&
      !event.target.closest('button, a, video, audio, img, [data-tooltip]') &&
      window.getSelection()?.isCollapsed === true
    );
  }

  function showActions(event: MouseEvent & { currentTarget: HTMLElement }) {
    if (event.defaultPrevented || !isMessageBody(event)) return;
    const trigger = event.currentTarget.querySelector<HTMLButtonElement>('.actions-trigger');
    if (!trigger) return;
    event.preventDefault();
    trigger.click();
  }

  const selectedIndex = $derived(onselect ? messages.findIndex(({ id }) => id === selectedId) : -1);
  $effect(() => {
    if (selectedIndex < 0 || !scroll) return;
    const row = scroll.querySelector('.editing');
    if (!row) return;
    const bounds = scroll.getBoundingClientRect();
    const { top, bottom } = row.getBoundingClientRect();
    if (top < bounds.top || bottom > bounds.bottom)
      scroll.scrollTop += Math.min(top - bounds.top, bottom - bounds.bottom);
  });

  function localize(element: HTMLTimeElement, now: number) {
    const ms = Number(element.dataset.modChatUnix) * 1000;
    if (!Number.isFinite(new Date(ms).getTime())) return;
    const label = discord.timestamp(ms, element.dataset.modChatTimeStyle ?? 'f', now);
    if (element.textContent !== label) element.textContent = label;
  }

  const relative = new SvelteSet<HTMLTimeElement>();
  const hasRelative = $derived(relative.size > 0);

  function timestamps(html: string) {
    if (!html.includes('data-mod-chat-unix')) return;
    return (markup: HTMLElement) => {
      const times = markup.querySelectorAll<HTMLTimeElement>('time[data-mod-chat-unix]');
      const now = Date.now();
      for (const element of times) {
        localize(element, now);
        if (element.dataset.modChatTimeStyle === 'R') relative.add(element);
      }
      return () => {
        for (const element of times) relative.delete(element);
      };
    };
  }

  function refreshRelative() {
    const now = Date.now();
    for (const element of relative) localize(element, now);
  }

  $effect(() => {
    if (!active || !visible || !hasRelative) return;
    // Refresh immediately on resume without restarting the timer as messages arrive.
    untrack(refreshRelative);
    const timer = setInterval(refreshRelative, 30_000);
    return () => clearInterval(timer);
  });

  $effect(() => {
    if (!menu) return;
    const { button } = menu;
    const container = scroll;
    if (!active || !visible || !selected || !container) {
      panel.hidePopover();
      return;
    }
    return observePopoverPosition(panel, button, () => {
      const bounds = container.getBoundingClientRect();
      const trigger = button.getBoundingClientRect();
      if (trigger.bottom <= bounds.top || trigger.top >= bounds.bottom) panel.hidePopover();
      else positionPanel(panel, button, 'end');
    });
  });

  async function copyMessage(message: Message) {
    panel.hidePopover();
    const center = getCenter();
    try {
      await navigator.clipboard.writeText(message.copy_text);
    } catch {
      center.notify({
        title: 'Chat',
        tone: 'negative',
        message: 'Could not copy the message. Select the text and copy it manually.',
        group_key: 'chat.copy',
      });
    }
  }

  function selectReply(message: Message) {
    panel.hidePopover();
    onreply?.(message);
  }
</script>

<svelte:document onvisibilitychange={() => (visible = !document.hidden)} />

{#snippet attachment(asset: Message['assets'][number])}
  {#if !asset.url}
    <span>{asset.label}</span>
  {:else if asset.kind === 'video'}
    <!-- svelte-ignore a11y_media_has_caption: Relayed videos do not provide caption tracks. -->
    <video src={asset.url} controls preload="none" aria-label={asset.label}></video>
  {:else if asset.kind === 'audio'}
    <audio src={asset.url} controls preload="none" aria-label={asset.label}></audio>
  {:else}
    <a href={asset.url} target="_blank" rel="noopener noreferrer">
      {#if asset.kind === 'image'}
        <img
          src={asset.url}
          alt={asset.label}
          loading="lazy"
          decoding="async"
          referrerpolicy="no-referrer"
        />
      {:else}
        {asset.label}
      {/if}
    </a>
  {/if}
{/snippet}

{#snippet markup(source: string)}
  <!-- Only reattach timestamps when the HTML changes. -->
  {@const html = source}
  <div class="markup" {@attach timestamps(html)}>{@html html}</div>
{/snippet}

<div class="timeline">
  <!-- svelte-ignore a11y_no_noninteractive_tabindex (Keyboard users need to scroll the timeline.) -->
  <div
    class="chat-scroll"
    class:following={!onselect && lastRead === null}
    bind:this={scroll}
    role="log"
    aria-label="Chat messages"
    tabindex="0"
  >
    <div bind:this={content}>
      {#if messages.length === 0}
        <p class="chat-empty">No messages yet.</p>
      {/if}
      {#each messages as message (message.id)}
        {@const ms = message.timestamp * 1000}
        {@const continued = groupMessages && message.group_with_previous}
        <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_noninteractive_element_interactions (The preview offers the same selection through its event picker.) -->
        <article
          class:continued
          class:selectable={!!onselect}
          class:editing={message.id === selectedId}
          oncontextmenu={showActions}
          onclick={onselect
            ? (event) => {
                if (isMessageBody(event)) onselect?.(message.id);
              }
            : undefined}
          class="chat-message {message.source_kind}"
          class:addressed={message.addressed_to_viewer}
          style:--source={`var(--chat-${message.source_kind}-color)`}
          data-source={message.source}
        >
          {#if !continued}
            <div class="message-head">
              <div class="author">
                <ChatAvatar {message} {gameIcon} />
                <strong style:--author-color={message.color}>{message.author}</strong>
              </div>
              <div class="chat-badges">
                {#each message.badges as badge}
                  <span data-tone={badge.tone} style:--badge={`var(--chat-${badge.tone}-color)`}>
                    {badge.text}
                  </span>
                {/each}
                <span class="source">{message.source}</span>
              </div>
            </div>
          {/if}
          {#if message.reference}
            <div class="reference">
              <strong>{message.reference.label}</strong>
              {@render markup(message.reference.html)}
            </div>
          {/if}
          <div class="message-line">
            <div class="message-content">
              {@render markup(message.html)}
              {#if message.assets.length}
                <div class="assets">
                  {#each message.assets as asset}
                    {@render attachment(asset)}
                  {/each}
                </div>
              {/if}
            </div>
            <time datetime={new Date(ms).toISOString()} data-tooltip={clock.withSeconds(ms)}>
              {discord.message(ms)}
            </time>
            {#if message.copy_text || onreply}
              <button
                class="actions-trigger"
                type="button"
                aria-label="Message actions"
                popovertarget={menuId}
                onclick={(event) => (menu = { id: message.id, button: event.currentTarget })}
                >⋮</button
              >
            {/if}
          </div>
        </article>
      {/each}
    </div>
  </div>
  {#if lastRead !== null}
    <button type="button" class="latest primary" onclick={follow}>
      <Icon name="chevrons-down" />Jump to latest{unread > 0 ? ' · ' + unread + ' new' : ''}
    </button>
  {/if}
</div>

<div
  bind:this={panel}
  class="action-menu"
  id={menuId}
  popover="auto"
  ontoggle={() => {
    if (!panel.matches(':popover-open')) menu = undefined;
  }}
>
  {#if selected}
    {@const message = selected}
    {#if message.copy_text}
      <button type="button" onclick={() => copyMessage(message)}>Copy</button>
    {/if}
    {#if onreply}
      <button type="button" onclick={() => selectReply(message)}>Reply</button>
    {/if}
  {/if}
</div>

<style>
  .timeline {
    position: relative;
    flex: 1 0 auto;
    height: var(--chat-height, 0px);
    min-height: var(--chat-min-height, 9rem);
  }
  .chat-scroll {
    position: absolute;
    inset: 0;
    container-type: inline-size;
    overflow: auto;
    overscroll-behavior: contain;
    --focus-outline-offset: -2px;
    border-block: 1px solid var(--mod-border);
  }
  .chat-scroll.following {
    /* At the history limit, replacing an old line can leave the total height unchanged. */
    overflow-anchor: none;
  }
  .latest {
    position: absolute;
    bottom: 0.75rem;
    left: 50%;
    translate: -50%;
    max-width: 95%;
    min-height: 2rem;
    white-space: normal;
    box-shadow: 0 2px 8px var(--mod-bg);
  }
  .chat-message {
    padding: 7px 12px 9px;
    border-left: var(--chat-rail-width, 2px) solid var(--source);
    font-size: var(--chat-message-size, 0.9375rem);
    line-height: 1.4;
  }
  .chat-message:has([data-tone='warning']) {
    background: color-mix(in srgb, var(--chat-warning-color) 5%, transparent);
  }
  .chat-message:has([data-tone='error']) {
    background: color-mix(in srgb, var(--chat-error-color) 5%, transparent);
  }
  .chat-message.addressed {
    background: color-mix(in srgb, var(--chat-mention-color) 8%, transparent);
  }
  .selectable {
    cursor: pointer;
  }
  .chat-message:hover,
  .chat-message:focus-within {
    background: var(--mod-accent-wash);
  }
  .editing {
    box-shadow: inset 0 0 0 1px var(--mod-accent);
  }
  .chat-message + .chat-message:not(.continued) {
    border-top: 1px solid var(--mod-border);
  }
  .chat-message:has(+ .continued) {
    padding-bottom: 0;
  }
  .continued {
    padding-top: 2px;
  }
  .message-head,
  .message-line,
  .author {
    display: flex;
    align-items: center;
    gap: 6px;
    min-width: 0;
  }
  .message-head {
    margin-bottom: 2px;
    flex-wrap: wrap;
    overflow-wrap: anywhere;
  }
  .author {
    font-size: 0.875rem;
  }
  .author strong {
    color: var(--author-color);
  }
  @supports (color: oklch(from red l c h)) {
    .author strong {
      color: oklch(from var(--author-color) max(l, var(--chat-author-min-lightness, 0.67)) c h);
    }
  }
  .chat-badges {
    justify-content: flex-end;
  }
  .chat-badges span {
    --ink: var(--badge, var(--source));
    font-size: 0.65rem;
    letter-spacing: 0.03em;
    padding: 1px 5px;
    line-height: 1.35;
    color: color-mix(in srgb, var(--ink) 55%, var(--mod-text));
    background: color-mix(in srgb, var(--ink) 14%, var(--mod-card));
    border-color: color-mix(in srgb, var(--ink) 34%, var(--mod-card));
  }
  .message-line {
    align-items: flex-start;
  }
  .message-content {
    flex: 1;
    min-width: 0;
    overflow-wrap: anywhere;
  }
  .message-line time {
    color: var(--mod-muted);
    font-size: 0.7rem;
    line-height: 1.3125rem;
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }
  .markup {
    white-space: pre-wrap;
    overflow-wrap: anywhere;
  }
  .markup :global(a) {
    color: var(--mod-accent);
  }
  .markup :global(.mod-chat-markup-heading) {
    color: var(--mod-accent-text-strong);
    font-size: 1em;
    font-weight: 750;
  }
  .markup :global(.mod-chat-markup-heading-1) {
    font-size: 1.3em;
  }
  .markup :global(.mod-chat-markup-heading-2) {
    font-size: 1.15em;
  }
  .markup :global(.mod-chat-markup-subtext) {
    font-size: 0.8em;
    color: var(--mod-muted);
  }
  .markup :global(.mod-chat-markup-list) {
    margin: 0;
    padding-left: 1.5em;
  }
  .markup :global(blockquote) {
    margin: 0;
    border-left: 3px solid var(--mod-accent-border);
    padding-left: 0.65em;
    color: var(--mod-muted);
  }
  .markup :global(.mod-chat-inline-code),
  .markup :global(pre) {
    background: var(--mod-card-2);
    border: 1px solid var(--mod-border);
    padding: 0.05em 0.25em;
  }
  .markup :global(pre) {
    margin: 0;
    padding: 0.5em;
    overflow: auto;
    white-space: pre-wrap;
  }
  .markup :global(.mod-chat-spoiler) {
    color: transparent;
    background: var(--mod-border);
  }
  .markup :global(.mod-chat-spoiler:hover),
  .markup :global(.mod-chat-spoiler:focus-within) {
    color: inherit;
    background: transparent;
  }
  .markup :global(.mod-chat-spoiler:not(:hover, :focus-within) *) {
    color: transparent;
    background: transparent;
    border-color: transparent;
  }
  .assets {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    margin-top: 6px;
  }
  .assets img,
  .assets video {
    display: block;
    max-width: min(100%, 25rem);
    max-height: 20rem;
  }
  .assets audio {
    max-width: 100%;
  }
  .assets > a {
    min-width: 0;
  }
  .reference {
    overflow-wrap: anywhere;
    margin: 4px 0;
    padding: 4px 8px;
    border-left: 2px solid var(--mod-accent);
    background: var(--mod-accent-wash);
    color: var(--mod-muted);
    font-size: 0.8125rem;
  }
  .reference strong {
    color: var(--mod-accent-text);
    font-size: 0.75rem;
  }
  .actions-trigger {
    position: sticky;
    top: 0;
    min-height: 1.3125rem;
    width: 1.5rem;
    padding: 0;
    border: 0;
    background: transparent;
    color: var(--mod-muted);
  }
  @media (hover: hover) and (pointer: fine) {
    .message-line time {
      order: 1;
    }
    .chat-message:not(:hover, :focus-within) .actions-trigger {
      opacity: 0;
    }
  }
  @media (pointer: coarse) {
    .actions-trigger {
      min-height: 1.5rem;
      width: 1.75rem;
    }
  }
  @container (width < 600px) {
    .chat-message {
      padding-inline: 10px 6px;
    }
    .message-line {
      gap: 4px;
    }
  }
  .chat-empty {
    padding: 12px;
  }
</style>
