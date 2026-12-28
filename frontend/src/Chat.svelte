<script lang="ts">
  import ErrorToast from './lib/notifications/ErrorToast.svelte';
  import { tick, untrack } from 'svelte';
  import AppShell from './lib/AppShell.svelte';
  import { api, errorMessage, sessionExpired, validatedData } from './lib/api';
  import { randomId } from './lib/id';
  import { livePanel, requirePanelViewer } from './lib/live-panel.svelte';
  import { provideRecovery, useRecovery } from './lib/notifications';
  import { redirectToSignIn, signInHref } from './lib/signin';
  import { appSegments } from './lib/pages';
  import ChatTimeline from './lib/ChatTimeline.svelte';
  import {
    chatSnapshot,
    appendSent,
    type Configuration,
    type Snapshot,
    type Message,
  } from './lib/chat';

  let {
    nodeName: suppliedNode,
    appName: suppliedApp,
    userId: workspaceUser,
    active = true,
    popout,
  }: {
    nodeName?: string;
    appName?: string;
    userId?: string;
    active?: boolean;
    popout?: string | null;
  } = $props();
  const { node, app, inline } = untrack(() => {
    if (suppliedNode !== undefined || suppliedApp !== undefined) {
      if (!suppliedNode || !suppliedApp) throw new Error('A chat node and app are required.');
      return { node: suppliedNode, app: suppliedApp, inline: true };
    }
    const path = appSegments(location.pathname);
    if (path?.page !== 'chat') throw new Error('The chat address is invalid.');
    return {
      node: path.node_name,
      app: path.app_name,
      inline: false,
    };
  });
  const params = { path: { node_name: node, app_name: app } };
  const url = new URL(
    `/api/chat/${encodeURIComponent(node)}/${encodeURIComponent(app)}/events`,
    location.origin,
  );
  const embedded = inline || new URLSearchParams(location.search).get('embedded') === '1';
  const sessionId = randomId();
  let config = $state.raw<Configuration | null>(null);
  let snapshot = $state.raw<Snapshot | null>(null);
  let stopReason = $state<string | null>(null);
  let sendError = $state<string | null>(null);
  const recovery = inline ? useRecovery() : provideRecovery(() => config?.identity.user_id ?? null);
  let connection = $state<'checking' | 'connecting' | 'live'>('checking');
  let sending = $state(false);
  let text = $state('');
  const canSend = $derived(
    active && connection !== 'checking' && config?.can_send && !sending && !!text.trim(),
  );
  let reply = $state.raw<Message | null>(null);
  let timeline = $state<ChatTimeline>();
  let input = $state<HTMLInputElement>();

  function signOut(): void {
    if (embedded && window.top && window.top !== window) {
      const location = window.top.location;
      location.replace(signInHref(location.pathname + location.search + location.hash));
    } else redirectToSignIn();
  }

  function clearDraft() {
    text = '';
    reply = null;
    sendError = null;
  }

  livePanel(() => active, {
    ...recovery.stream('Chat'),
    url,
    denied: 'You no longer have access to this chat.',
    onSignOut: signOut,
    async prepare(signal) {
      const { snapshot: history, ...data } = validatedData(
        await api.GET('/api/chat/{node_name}/{app_name}/config', { params, signal }),
        {},
      );
      signal.throwIfAborted();
      if (workspaceUser !== undefined) requirePanelViewer(workspaceUser, data.identity.user_id);
      const initial = chatSnapshot(history);
      if (config && config.identity.user_id !== data.identity.user_id) clearDraft();
      config = data;
      connection = 'connecting';
      snapshot = initial;
      return data.heartbeat_seconds;
    },
    receive(value) {
      snapshot = chatSnapshot(value);
      connection = 'live';
    },
    onDisconnect() {
      connection = 'checking';
    },
    onStop(message) {
      clearDraft();
      config = null;
      snapshot = null;
      stopReason = message;
    },
  });

  async function send(): Promise<void> {
    if (!config || !canSend) return;
    const userId = config.identity.user_id;
    sendError = null;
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
        snapshot = appendSent(snapshot, message, config.history_limit);
        timeline?.follow();
      }
      if (active) input?.focus();
    } catch (cause) {
      if (sessionExpired(cause)) signOut();
      else if (config?.identity.user_id === userId)
        sendError = `Chat send failed: ${errorMessage(cause)}`;
    } finally {
      sending = false;
    }
  }

  async function selectReply(message: Message): Promise<void> {
    reply = message;
    await tick();
    if (active) input?.focus();
  }
</script>

{#snippet content()}
  <section class:standalone={!inline} class="chat-page panel flush-panel">
    {#if config && snapshot}
      <header class="chat-heading panel-heading">
        <div>
          <h1>
            {config.title}
            <small>Chat</small>
          </h1>
          <span class="muted">{config.node}</span>
        </div>
        <div class="chat-badges">
          <span data-tooltip={snapshot.endpoints.join('\n')}>
            {snapshot.endpoint_count}
            {snapshot.endpoint_count === 1 ? 'endpoint' : 'endpoints'}
          </span>
          <span>
            {connection === 'live'
              ? 'Live'
              : connection === 'connecting'
                ? 'Connecting'
                : 'Reconnecting'}
          </span>
          <span>{snapshot.status}</span>
          {#if snapshot.players}
            <span>{snapshot.players}</span>
          {/if}
        </div>
        {#if !embedded || popout}
          <div class="panel-actions action-group">
            {#if popout}
              <a class="button" href={popout} target="_blank" rel="noopener">Pop Out</a>
            {:else}
              <a class="button" href={config.app_url}>App</a>
            {/if}
            {#if config.map_url}
              <a class="button" href={config.map_url}>Map</a>
            {/if}
          </div>
        {/if}
      </header>
      <ChatTimeline
        bind:this={timeline}
        messages={snapshot.messages}
        use24Hour={config.use_24_hour_time}
        {active}
        {embedded}
        onreply={config.can_send ? selectReply : undefined}
      />
      <form
        class="composer"
        onsubmit={(event) => {
          event.preventDefault();
          void send();
        }}
      >
        {#if sendError}<ErrorToast title="Chat" message={sendError} />{/if}
        {#if reply}
          <div class="reply">
            <div>
              <div>Replying to <strong>{reply.author}</strong></div>
              {#if reply.copy_text}<div class="muted">{reply.copy_text}</div>{/if}
            </div>
            <button type="button" onclick={() => (reply = null)}>Cancel</button>
          </div>
        {/if}
        <div class="control-group">
          <input
            bind:this={input}
            bind:value={text}
            maxlength={config.max_message_length}
            placeholder="Write to the relay"
            disabled={!config.can_send}
            aria-label="Message"
          />
          <button type="submit" disabled={!canSend}>
            Send <small>{text.length} / {config.max_message_length}</small>
          </button>
        </div>
        {#if !config.can_send}
          <p>Chat relay delivery is not available on this node.</p>
        {/if}
      </form>
    {:else if stopReason}
      <div class="chat-error" role="alert">{stopReason}</div>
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
    container: chat / inline-size;
    display: flex;
    flex-direction: column;
  }
  :global(main):has(> .standalone) {
    flex: 1 0 0;
    padding-block: 0;
  }
  .standalone {
    --chat-min-height: 9rem;
  }
  .standalone :global(.chat-scroll) {
    flex: 1 0 0;
  }
  .chat-heading {
    border-bottom: 0;
    overflow-wrap: anywhere;
  }
  .chat-badges {
    align-self: center;
    padding: 8px 12px;
  }
  .chat-heading h1 {
    margin: 0;
    font-size: 1.2rem;
  }
  .chat-heading small,
  .muted {
    color: var(--mod-dim);
  }
  .control-group {
    border: 0;
  }
  .composer p,
  .reply > div {
    padding: 8px 12px;
    font-size: 0.8rem;
  }
  .reply {
    display: flex;
    border-bottom: 1px solid var(--mod-border);
  }
  .reply > div {
    flex: 1;
    min-width: 0;
  }
  .reply > div > div {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .reply button {
    border-width: 0 0 0 1px;
  }
  .chat-error,
  .chat-empty {
    padding: 12px;
  }
  .chat-error {
    color: var(--mod-warning);
  }
  @container chat (width < 660px) {
    .chat-badges {
      order: 1;
      flex-basis: 100%;
      border-top: 1px solid var(--mod-border);
    }
  }
</style>
