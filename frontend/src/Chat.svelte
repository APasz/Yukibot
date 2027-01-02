<script lang="ts">
  import ErrorToast from './lib/notifications/ErrorToast.svelte';
  import { tick, untrack } from 'svelte';
  import AppShell from './lib/AppShell.svelte';
  import TooltipControl from './lib/TooltipControl.svelte';
  import { api, errorMessage, sessionExpired, validatedData } from './lib/api';
  import { appIconSource } from './lib/app-icons';
  import { randomId } from './lib/id';
  import { livePanel, requirePanelViewer } from './lib/live-panel.svelte';
  import { notificationsFor, provideRecovery, useRecovery } from './lib/notifications';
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
  const connectionLabels = { checking: 'Reconnecting', connecting: 'Connecting', live: 'Live' };
  let connection = $state<keyof typeof connectionLabels>('checking');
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

  const live = livePanel(() => active, {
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
      snapshot = chatSnapshot(value, snapshot);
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
      const result = await api.POST('/api/chat/{node_name}/{app_name}/messages', {
        params,
        body: { content, reply_to_event_id: target?.id ?? null, session_id: sessionId },
        // A broken confirmation body must not turn an accepted send into a failed one.
        parseAs: 'stream',
      });
      const confirmation: unknown = result.response.ok
        ? await result.response.json().catch(() => null)
        : null;
      if (!snapshot || config?.identity.user_id !== userId) return;
      if (!result.response.ok) validatedData(result);
      if (text.trim() === content) text = '';
      if (reply?.id === target?.id) reply = null;
      const next = appendSent(snapshot, confirmation, config.history_limit);
      if (next) snapshot = next;
      else {
        notificationsFor(userId).notify({
          title: 'Chat',
          tone: 'warning',
          message: 'The relay accepted your message but returned invalid data. Refreshing chat.',
        });
        void live.refresh();
      }
      timeline?.follow();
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

<svelte:head>
  {#if !inline}
    <title>{config?.title ?? app} · Chat · Yukibot</title>
  {/if}
</svelte:head>

<svelte:window
  onbeforeunload={(event) => {
    if (text.trim() || reply || sending) event.preventDefault();
  }}
/>

{#snippet content()}
  <section class:standalone={!inline} class="chat-page panel flush-panel">
    {#if config && snapshot}
      {@const endpoints =
        snapshot.endpoint_count + (snapshot.endpoint_count === 1 ? ' endpoint' : ' endpoints')}
      <header class="chat-heading" style:--app-color={inline ? undefined : config.color}>
        {#if !inline}
          <div class="identity">
            <h1 aria-label={config.title + ' Chat'}>{config.title}</h1>
            <span class="badge">{config.node}</span>
          </div>
        {/if}
        <div class="chat-badges">
          <span role="status" class="connection" class:live={connection === 'live'}>
            {connectionLabels[connection]}
          </span>
          {#if snapshot.endpoints.length}
            <TooltipControl
              class="endpoints"
              label={endpoints}
              tooltip={snapshot.endpoints.join('\n')}
            >
              {endpoints}
            </TooltipControl>
          {:else}
            <span>{endpoints}</span>
          {/if}
          {#if !inline}
            <span>{snapshot.status}</span>
            {#if snapshot.players}
              <span class="accent-badge">{snapshot.players}</span>
            {/if}
          {/if}
        </div>
        {#if !embedded || popout}
          <div class="action-group">
            <a class="button" href={popout ?? config.app_url} target="_blank" rel="noopener">
              {popout ? 'Pop Out' : 'App'}
            </a>
            {#if config.map_url}
              <a class="button" href={config.map_url} target="_blank" rel="noopener">Map</a>
            {/if}
          </div>
        {/if}
      </header>
      <ChatTimeline
        bind:this={timeline}
        messages={snapshot.messages}
        gameIcon={appIconSource(config.scope, config.install_profile, snapshot.minecraft_loader)}
        preferences={config.identity.date_time}
        {active}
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
          {#if text.length}
            <small class:limit={text.length === config.max_message_length}
              >{text.length} / {config.max_message_length}</small
            >
          {/if}
          <button type="submit" class="primary" disabled={!canSend}>Send</button>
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
  <AppShell identity={config?.identity ?? null} showHeader={false} liveTransfers={false}>
    {@render content()}
  </AppShell>
{/if}

<style>
  .chat-page {
    container: chat / inline-size;
    display: flex;
    flex-direction: column;
    flex: 1 0 auto;
  }
  :global(.app-shell):has(.standalone) {
    margin-inline: 0;
  }
  :global(main):has(> .standalone) {
    flex: 1 0 auto;
    padding-block: 0;
  }
  .standalone {
    border: 0;
  }
  .chat-heading,
  .identity {
    display: flex;
    flex-wrap: wrap;
    overflow-wrap: anywhere;
  }
  .chat-heading {
    background: var(--mod-card-2);
  }
  .standalone .chat-heading {
    --stripe: var(--app-color, var(--mod-accent));
    border-top: 3px solid var(--stripe);
    background: linear-gradient(
      100deg,
      color-mix(in srgb, var(--stripe) 12%, var(--mod-card-2)),
      var(--mod-card-2) 50%
    );
  }
  .identity {
    min-width: 0;
    align-items: center;
    padding: 7px 12px;
    gap: 6px 10px;
  }
  h1 {
    margin: 0;
    font-size: 1.2rem;
    letter-spacing: -0.03em;
  }
  .chat-badges {
    align-items: center;
    padding: 6px 12px;
    gap: 6px;
    color: var(--mod-muted);
    margin-left: 0;
  }
  .standalone .chat-badges {
    margin-left: auto;
  }
  .chat-badges span,
  .chat-badges :global(.endpoints) {
    min-height: 0;
    padding: 2px 6px;
    font-weight: 600;
  }
  .chat-badges :global(.endpoints) {
    background: transparent;
    color: inherit;
  }
  .chat-badges .connection {
    border: 0;
    padding-left: 0;
    color: var(--mod-warning-text);
  }
  .connection::before {
    content: '';
    display: inline-block;
    width: 6px;
    height: 6px;
    margin-right: 6px;
    vertical-align: 2px;
    border-radius: 50%;
    background: var(--mod-warning);
  }
  .chat-badges .live {
    color: var(--mod-positive-text);
  }
  .live::before {
    background: var(--mod-positive);
  }
  .action-group {
    border: 0;
    border-left: 1px solid var(--mod-border);
  }
  .chat-page:not(.standalone) .action-group {
    margin-left: auto;
  }
  .control-group {
    min-height: 44px;
    background: var(--mod-card-2);
    border: 0;
  }
  .control-group input {
    background: transparent;
  }
  .control-group small {
    align-self: center;
    padding-inline: 8px;
    font-size: 0.7rem;
    font-variant-numeric: tabular-nums;
    color: var(--mod-muted);
  }
  .control-group .limit {
    color: var(--mod-warning);
  }
  .control-group button {
    min-width: 4.5rem;
    color: var(--mod-accent-text-strong);
    font-size: 0.85rem;
    font-weight: 700;
  }
  .composer p,
  .reply > div {
    padding: 6px 12px;
    font-size: 0.8rem;
  }
  .reply {
    display: flex;
    border-bottom: 1px solid var(--mod-border);
    background: var(--mod-accent-wash);
    color: var(--mod-accent-text);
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
    .standalone .chat-badges {
      order: 1;
      flex-basis: 100%;
      border-top: 1px solid var(--mod-border);
    }
    .standalone .action-group {
      margin-left: auto;
    }
  }
</style>
