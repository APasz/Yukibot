<script lang="ts">
  import type { Message } from './chat';
  import { useNotificationCenter } from './notifications/runtime';
  import { observePopoverPosition, positionPanel } from './popover';
  import { discordClock } from './time';

  let {
    messages,
    use24Hour,
    active = true,
    embedded = false,
    groupMessages = true,
    selectedId,
    onselect,
    onreply,
  }: {
    messages: readonly Message[];
    use24Hour: boolean;
    active?: boolean;
    embedded?: boolean;
    groupMessages?: boolean;
    selectedId?: string;
    onselect?: (id: string) => void;
    onreply?: (message: Message) => void;
  } = $props();

  const getCenter = useNotificationCenter();
  const clock = $derived(discordClock(use24Hour));
  let scroll = $state<HTMLDivElement>();
  let visible = $state(!document.hidden);
  const menuId = $props.id();
  let panel: HTMLDivElement;
  let menu = $state.raw<{ id: string; button: HTMLButtonElement }>();
  const selected = $derived(menu && messages.find((message) => message.id === menu?.id));
  const followThreshold = 40;
  let stick = true;

  export function follow() {
    stick = true;
    followLatest();
  }

  function followLatest() {
    if (!onselect && active && visible && stick && scroll) scroll.scrollTop = scroll.scrollHeight;
  }

  $effect(() => {
    if (!scroll || !active || onselect) return;
    const observer = new ResizeObserver(followLatest);
    observer.observe(scroll);
    return () => observer.disconnect();
  });

  function selectMessage(event: MouseEvent, id: string) {
    if (!(event.target instanceof Element) || event.target.closest('button, a, video, audio'))
      return;
    if (window.getSelection()?.isCollapsed) onselect?.(id);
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
    const label = clock.timestamp(ms, element.dataset.modChatTimeStyle ?? 'f', now);
    if (element.textContent !== label) element.textContent = label;
  }

  $effect(() => {
    if (!active || !visible || !scroll || !messages.length) return;
    const relative: HTMLTimeElement[] = [];
    const now = Date.now();
    for (const element of scroll.querySelectorAll<HTMLTimeElement>('time[data-mod-chat-unix]')) {
      localize(element, now);
      if (element.dataset.modChatTimeStyle === 'R') relative.push(element);
    }
    followLatest();
    if (!relative.length) return;
    const timer = setInterval(() => {
      const now = Date.now();
      for (const element of relative) localize(element, now);
    }, 30_000);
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
    <video
      src={asset.url}
      onloadedmetadata={followLatest}
      controls
      preload="metadata"
      aria-label={asset.label}
    ></video>
  {:else if asset.kind === 'audio'}
    <audio src={asset.url} controls preload="metadata" aria-label={asset.label}></audio>
  {:else}
    <a href={asset.url} target="_blank" rel="noopener noreferrer">
      {#if asset.kind === 'image'}
        <img
          src={asset.url}
          alt={asset.label}
          loading="lazy"
          onload={followLatest}
          referrerpolicy="no-referrer"
        />
      {:else}
        {asset.label}
      {/if}
    </a>
  {/if}
{/snippet}

<div
  class="chat-scroll"
  class:embedded
  bind:this={scroll}
  onscroll={() => {
    if (scroll)
      stick = scroll.scrollHeight - scroll.clientHeight - scroll.scrollTop < followThreshold;
  }}
  aria-label="Chat messages"
>
  {#if messages.length === 0}
    <p class="chat-empty">No messages yet.</p>
  {/if}
  {#each messages as message (message.id)}
    {@const continued = groupMessages && message.group_with_previous}
    <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_noninteractive_element_interactions (The preview offers the same selection through its event picker.) -->
    <article
      class:continued
      class:selectable={!!onselect}
      class:editing={message.id === selectedId}
      onclick={onselect ? (event) => selectMessage(event, message.id) : undefined}
      class="chat-message {message.source_kind}"
    >
      {#if !continued}
        <div class="message-head">
          <div class="author">
            {#if message.avatar}
              <img
                src={message.avatar}
                alt=""
                loading="lazy"
                onload={followLatest}
                referrerpolicy="no-referrer"
              />
            {/if}
            <strong style:color={message.color}>{message.author}</strong>
          </div>
          <div class="chat-badges">
            {#each message.badges as badge}
              <span data-tone={badge.tone}>
                {badge.text}
              </span>
            {/each}
            <span>{message.source}</span>
          </div>
        </div>
      {/if}
      {#if message.reference}
        <div class="reference">
          <strong>{message.reference.label}</strong>
          <div class="markup">{@html message.reference.html}</div>
        </div>
      {/if}
      <div class="message-line">
        <div class="message-content">
          <div class="markup">{@html message.html}</div>
          {#if message.assets.length}
            <div class="assets">
              {#each message.assets as asset}
                {@render attachment(asset)}
              {/each}
            </div>
          {/if}
        </div>
        <time datetime={new Date(message.timestamp * 1000).toISOString()}>
          {clock.message(message.timestamp * 1000)}
        </time>
        {#if message.copy_text || onreply}
          <button
            class="actions-trigger"
            type="button"
            aria-label="Message actions"
            popovertarget={menuId}
            onclick={(event) => (menu = { id: message.id, button: event.currentTarget })}>⋮</button
          >
        {/if}
      </div>
    </article>
  {/each}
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
  .chat-scroll {
    container-type: inline-size;
    height: var(--chat-height, min(60vh, 40rem));
    min-height: var(--chat-min-height, 20rem);
    overflow: auto;
    overscroll-behavior: contain;
    border-block: 1px solid var(--mod-border);
  }
  .chat-scroll.embedded {
    height: min(55vh, 36rem);
  }
  .chat-message {
    padding: 10px 12px;
    border-bottom: 1px solid var(--mod-border);
    border-left: 3px solid var(--mod-border);
  }
  .chat-message.game {
    border-left-color: var(--mod-accent);
  }
  .chat-message.system {
    border-left-color: var(--mod-warning);
  }
  .selectable {
    cursor: pointer;
  }
  .selectable:hover {
    background: var(--mod-accent-wash);
  }
  .editing {
    box-shadow: inset 0 0 0 1px var(--mod-accent);
  }
  .chat-message.continued {
    padding-top: 3px;
    border-top: 0;
  }
  .message-head,
  .message-line,
  .author {
    display: flex;
    align-items: flex-start;
    gap: 8px;
    min-width: 0;
  }
  .message-head {
    align-items: center;
    flex-wrap: wrap;
    overflow-wrap: anywhere;
    margin-bottom: 5px;
  }
  .author {
    align-items: center;
  }
  .author strong {
    min-width: 0;
  }
  .author img {
    width: 25px;
    height: 25px;
    object-fit: cover;
    border-radius: 50%;
  }
  .message-content {
    flex: 1;
    min-width: 0;
    overflow-wrap: anywhere;
  }
  .message-line time {
    color: var(--mod-dim);
    font-size: 0.7rem;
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
    padding: 6px 10px;
    border-left: 2px solid var(--mod-accent);
    color: var(--mod-dim);
    font-size: 0.85rem;
  }
  @container (max-width: 600px) {
    .chat-badges {
      margin-left: 0;
    }
  }
  .actions-trigger {
    min-height: 1.5rem;
    width: 1.5rem;
    padding: 0;
    border: 0;
    background: transparent;
  }
  .chat-empty {
    padding: 12px;
  }
</style>
