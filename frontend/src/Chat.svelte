<script lang="ts">
  import { untrack } from 'svelte';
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
  let actionError = $state<string | null>(null);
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
    actionError = null;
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
        snapshot = appendSent(snapshot, message, config.history_limit);
        timeline?.follow();
      }
      if (active) input?.focus();
    } catch (cause) {
      if (sessionExpired(cause)) signOut();
      else if (config?.identity.user_id === userId)
        actionError = `Chat send failed: ${errorMessage(cause)}`;
    } finally {
      sending = false;
    }
  }

  function selectReply(message: Message): void {
    reply = message;
    input?.focus();
  }
</script>

{#snippet content()}
  <section class:embedded class="chat-page panel">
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
          <span title={snapshot.endpoints.join('\n')}>{snapshot.endpoint_count} endpoints</span>
          <span>{connection === 'live' ? 'Live' : 'Reconnecting'}</span>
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
        onerror={(message) => (actionError = message)}
      />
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
    display: flex;
    flex-direction: column;
    min-width: 0;
    padding: 0;
  }
  .chat-heading {
    margin: 0;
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
    .chat-heading {
      align-items: flex-start;
    }
    .chat-badges {
      margin-left: 0;
    }
  }
</style>
