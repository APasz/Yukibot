<script lang="ts">
  import { onMount, tick, untrack } from 'svelte';
  import AppShell from './lib/AppShell.svelte';
  import { api, errorMessage, sessionExpired, validatedData } from './lib/api';
  import { watchLive } from './lib/live';
  import { redirectToSignIn, signInHref } from './lib/signin';
  import { chatSegments } from './lib/pages';
  import {
    chatClock,
    chatSnapshot,
    appendSent,
    type Configuration,
    type Snapshot,
    type Message,
  } from './lib/chat';

  let { nodeName: suppliedNode, appName: suppliedApp }: { nodeName?: string; appName?: string } =
    $props();
  const { node, app, inline } = untrack(() => {
    if (suppliedNode !== undefined || suppliedApp !== undefined) {
      if (!suppliedNode || !suppliedApp) throw new Error('A chat node and app are required.');
      return { node: suppliedNode, app: suppliedApp, inline: true };
    }
    const path = chatSegments(location.pathname);
    if (!path) throw new Error('The chat address is invalid.');
    return {
      node: decodeURIComponent(path.node),
      app: decodeURIComponent(path.app),
      inline: false,
    };
  });
  const params = { path: { node_name: node, app_name: app } };
  const url = new URL(
    `/api/chat/${encodeURIComponent(node)}/${encodeURIComponent(app)}/events`,
    location.origin,
  );
  const embedded = inline || new URLSearchParams(location.search).get('embedded') === '1';
  const sessionId = Array.from(crypto.getRandomValues(new Uint8Array(16)), (value) =>
    value.toString(16).padStart(2, '0'),
  ).join('');
  let config = $state.raw<Configuration | null>(null);
  let snapshot = $state.raw<Snapshot | null>(null);
  let error = $state<string | null>(null);
  let actionError = $state<string | null>(null);
  let stopped = $state(false);
  const use24Hour = $derived(config?.use_24_hour_time);
  const clock = $derived(use24Hour === undefined ? null : chatClock(use24Hour));
  let connected = $state(false);
  let sending = $state(false);
  let text = $state('');
  let reply = $state.raw<Message | null>(null);
  let scroll = $state<HTMLDivElement>();
  let input = $state<HTMLInputElement>();
  const followThreshold = 40;
  let stick = true;
  let live: ReturnType<typeof watchLive>;

  function signOut(): void {
    if (embedded && window.top && window.top !== window) {
      const location = window.top.location;
      location.replace(signInHref(location.pathname + location.search + location.hash));
    } else redirectToSignIn();
  }

  function followLatest() {
    if (stick && scroll) scroll.scrollTop = scroll.scrollHeight;
  }

  async function applySnapshot(value: Snapshot) {
    snapshot = value;
    await tick();
    localizeTimes();
    followLatest();
  }

  function localizeTimes(relativeOnly = false) {
    if (!scroll || !clock || document.hidden) return;
    const selector = relativeOnly
      ? 'time[data-mod-chat-time-style="R"]'
      : 'time[data-mod-chat-unix]';
    const now = Date.now();
    for (const element of scroll.querySelectorAll<HTMLElement>(selector)) {
      const ms = Number(element.dataset.modChatUnix) * 1000;
      if (!Number.isFinite(new Date(ms).getTime())) continue;
      const label = clock.timestamp(ms, element.dataset.modChatTimeStyle ?? 'f', now);
      if (element.textContent !== label) element.textContent = label;
    }
  }

  function clearDraft() {
    text = '';
    reply = null;
    actionError = null;
  }

  onMount(() => {
    const currentTab = window.yukibotWorkspaceActive;
    let active = !inline || !currentTab || currentTab === 'chat';
    live = watchLive({
      url,
      initiallyPaused: !active,
      denied: 'You no longer have access to this chat.',
      onSignOut: signOut,
      async prepare(signal) {
        const { snapshot: history, ...data } = validatedData(
          await api.GET('/api/chat/{node_name}/{app_name}/config', { params, signal }),
          {},
        );
        signal.throwIfAborted();
        const initial = chatSnapshot(history);
        if (config && config.identity.user_id !== data.identity.user_id) clearDraft();
        config = data;
        await applySnapshot(initial);
        error = null;
        return data.heartbeat_seconds;
      },
      receive(value) {
        void applySnapshot(chatSnapshot(value));
        connected = true;
        error = null;
      },
      onDisconnect() {
        connected = false;
      },
      onFailure(message) {
        error = message;
      },
      onStop(message) {
        stopped = true;
        clearDraft();
        config = null;
        snapshot = null;
        error = message;
      },
    });
    function workspaceTab(event: Event): void {
      if (!inline || !(event instanceof CustomEvent) || typeof event.detail !== 'string') return;
      active = event.detail === 'chat';
      if (active) live.resume();
      else live.pause();
    }
    if (inline) window.addEventListener('yukibot-workspace-active', workspaceTab);
    const timer = setInterval(() => {
      if (active) localizeTimes(true);
    }, 30_000);
    return () => {
      window.removeEventListener('yukibot-workspace-active', workspaceTab);
      live.close();
      clearInterval(timer);
    };
  });

  async function send(): Promise<void> {
    if (!config?.can_send || sending || !text.trim()) return;
    const userId = config.identity.user_id;
    actionError = null;
    const content = text.trim();
    const target = reply;
    sending = true;
    try {
      const message = validatedData(
        await api.POST('/api/chat/{node_name}/{app_name}/messages', {
          params,
          body: { content, reply_to_event_id: target?.id ?? null, session_id: sessionId },
        }),
        {},
      );
      if (config?.identity.user_id !== userId) return;
      if (text.trim() === content) text = '';
      if (reply?.id === target?.id) reply = null;
      if (snapshot) {
        stick = true;
        await applySnapshot(appendSent(snapshot, message, config.history_limit));
      }
      input?.focus();
    } catch (cause) {
      if (sessionExpired(cause)) signOut();
      else if (config?.identity.user_id === userId)
        actionError = `Chat send failed: ${errorMessage(cause)}`;
    } finally {
      sending = false;
    }
  }

  function closeMenu(event: MouseEvent) {
    if (event.currentTarget instanceof HTMLElement) {
      event.currentTarget.closest('details')?.removeAttribute('open');
    }
  }

  async function copyMessage(event: MouseEvent, message: Message) {
    closeMenu(event);
    try {
      await navigator.clipboard.writeText(message.copy_text);
      actionError = null;
    } catch {
      actionError = 'Could not copy this message. Select the text to copy it manually.';
    }
  }

  function selectReply(event: MouseEvent, message: Message): void {
    closeMenu(event);
    reply = message;
    input?.focus();
  }
</script>

{#snippet attachment(asset: Message['assets'][number])}
  {#if !asset.url}
    <span>{asset.label}</span>
  {:else if asset.kind === 'video'}
    <!-- svelte-ignore a11y_media_has_caption: Relayed videos do not provide caption tracks. -->
    <video src={asset.url} controls preload="metadata" aria-label={asset.label}></video>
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

{#snippet content()}
  <section class:embedded class="chat-page panel">
    {#if config && snapshot && clock}
      <header class="chat-heading panel-heading">
        <div>
          <h1>
            {config.title}
            <small>Chat</small>
          </h1>
          <span class="muted">{config.node}</span>
        </div>
        <div class="chat-badges">
          <span title={snapshot.endpoints.join('\n')}>{snapshot.endpoint_count} endpoints</span>
          <span>{connected ? 'Live' : 'Reconnecting'}</span>
          <span>{snapshot.status}</span>
          {#if snapshot.players}
            <span>{snapshot.players}</span>
          {/if}
        </div>
        {#if !embedded}
          <div class="action-group">
            <a class="button" href={config.app_url}>App</a>
            {#if config.map_url}
              <a class="button" href={config.map_url}>Map</a>
            {/if}
          </div>
        {/if}
      </header>
      {#if error}
        <div class="chat-error" role="status">
          {error}
          <button type="button" onclick={() => live.retry()}>Retry</button>
        </div>
      {/if}
      <div
        class="chat-scroll"
        bind:this={scroll}
        onscroll={() => {
          if (scroll)
            stick = scroll.scrollHeight - scroll.clientHeight - scroll.scrollTop < followThreshold;
        }}
        aria-label="Chat messages"
      >
        {#if snapshot.messages.length === 0}
          <p class="chat-empty">No messages yet.</p>
        {/if}
        {#each snapshot.messages as message (message.id)}
          <article
            class:continued={message.group_with_previous}
            class="chat-message {message.source_kind}"
          >
            {#if !message.group_with_previous}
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
              <details class="message-menu" name="chat-actions">
                <summary aria-label="Message actions">⋮</summary>
                <div>
                  {#if message.copy_text}
                    <button type="button" onclick={(event) => copyMessage(event, message)}>
                      Copy
                    </button>
                  {/if}
                  {#if config.can_send}
                    <button type="button" onclick={(event) => selectReply(event, message)}>
                      Reply
                    </button>
                  {/if}
                </div>
              </details>
            </div>
          </article>
        {/each}
      </div>
      <form
        class="composer"
        onsubmit={(event) => {
          event.preventDefault();
          void send();
        }}
      >
        {#if actionError}
          <div class="chat-error" role="alert">
            {actionError}
            <button type="button" onclick={() => (actionError = null)}>Dismiss</button>
          </div>
        {/if}
        {#if reply}
          <div class="reply">
            Replying to <strong>{reply.author}</strong>
            {#if reply.copy_text}: {reply.copy_text}{/if}
            <button type="button" onclick={() => (reply = null)}>Cancel</button>
          </div>
        {/if}
        <div class="compose-row">
          <input
            bind:this={input}
            bind:value={text}
            maxlength={config.max_message_length}
            placeholder="Write to the relay"
            disabled={!config.can_send}
            aria-label="Message"
          />
          <button type="submit" disabled={!config.can_send || sending || !text.trim()}>
            Send <small>{text.length} / {config.max_message_length}</small>
          </button>
        </div>
        {#if !config.can_send}
          <p>Chat relay delivery is not available on this node.</p>
        {/if}
      </form>
    {:else if error}
      <div class="chat-error" role="alert">
        {error}
        {#if !stopped}
          <button type="button" onclick={() => live.retry()}>Retry</button>
        {/if}
      </div>
    {:else}
      <p class="chat-empty">Loading chat…</p>
    {/if}
  </section>
{/snippet}

{#if inline}
  {@render content()}
{:else}
  <AppShell
    identity={config?.identity ?? null}
    pageTitle={embedded ? undefined : 'Chat'}
    showHeader={!embedded}
    currentPage={location.pathname}
  >
    {@render content()}
  </AppShell>
{/if}

<style>
  .chat-page {
    display: flex;
    flex-direction: column;
    min-width: 0;
    padding: 0;
  }
  .chat-heading {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 12px;
  }
  .chat-heading h1 {
    margin: 0;
    font-size: 1.2rem;
  }
  .chat-heading small,
  .muted {
    color: var(--mod-dim);
  }
  .chat-badges {
    display: flex;
    gap: 4px;
    flex-wrap: wrap;
    margin-left: auto;
  }
  .chat-badges span {
    padding: 3px 6px;
    border: 1px solid var(--mod-border);
    font-size: 0.7rem;
    font-weight: 700;
  }
  .chat-scroll {
    height: min(60vh, 40rem);
    min-height: 20rem;
    overflow: auto;
    overscroll-behavior: contain;
    border-block: 1px solid var(--mod-border);
  }
  .embedded .chat-scroll {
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
    margin-bottom: 5px;
  }
  .author {
    align-items: center;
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
  .markup :global(pre) {
    overflow: auto;
    white-space: pre-wrap;
  }
  .markup :global(.mod-chat-spoiler) {
    color: transparent;
    background: var(--mod-border);
  }
  .markup :global(.mod-chat-spoiler:hover),
  .markup :global(.mod-chat-spoiler:focus) {
    color: inherit;
    background: transparent;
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
  .reference {
    margin: 4px 0;
    padding: 6px 10px;
    border-left: 2px solid var(--mod-accent);
    color: var(--mod-dim);
    font-size: 0.85rem;
  }
  .message-menu {
    position: relative;
  }
  .message-menu summary {
    cursor: pointer;
    list-style: none;
    padding: 0 5px;
  }
  .message-menu div {
    position: absolute;
    right: 0;
    z-index: 2;
    display: grid;
    background: var(--mod-card-2);
    border: 1px solid var(--mod-border);
  }
  .composer {
    padding: 10px;
  }
  .compose-row {
    display: flex;
  }
  .compose-row input {
    min-width: 0;
    flex: 1;
  }
  .compose-row button small {
    display: block;
  }
  .reply {
    display: flex;
    gap: 6px;
    align-items: center;
    padding: 5px;
  }
  .reply button {
    margin-left: auto;
  }
  .chat-error,
  .chat-empty {
    padding: 12px;
  }
  .chat-error {
    color: var(--mod-warning);
  }
  @media (max-width: 600px) {
    .chat-badges {
      margin-left: 0;
    }
    .chat-heading {
      align-items: flex-start;
    }
  }
</style>
