<script lang="ts">
  import { onMount, untrack } from 'svelte';
  import type { components } from './generated/api';
  import AppShell from './lib/AppShell.svelte';
  import Icon, { type IconName } from './lib/Icon.svelte';
  import { api, requireData } from './lib/api';
  import { pause, waitForVisible } from './lib/async';
  import { signInHref } from './lib/signin';
  import {
    notificationsFor,
    retryNotices,
    type MessagePatch,
    type NotificationHandle,
  } from './lib/notifications';
  import type { SigninPreview } from './lib/notice-previews';

  let { preview: initialPreview }: { preview?: SigninPreview } = $props();
  const preview = untrack(() => initialPreview);
  type Configuration = components['schemas']['SignInConfiguration'];
  type Node = components['schemas']['SignInNode'];
  const REQUEST_TIMEOUT_MS = 10_000;
  const NODE_REFRESH_MS = 15_000;
  const NODE_BACKOFF_LIMIT_MS = 60_000;
  const nodePresentation: Readonly<Record<Node['state'], { label: string; icon: IconName }>> = {
    alive: { label: 'Alive', icon: 'check' },
    down: { label: 'Down', icon: 'close' },
    checking: { label: 'Checking…', icon: 'spinner' },
    degraded: { label: 'High latency', icon: 'alert' },
  };
  const nodeTooltipId = $props.id();
  const query = new URLSearchParams(window.location.search);
  const nextPath = query.get('next_path') ?? '/';
  const oauthFailure = preview
    ? preview.failureDetail !== undefined
    : window.location.pathname.replace(/\/+$/, '') === '/auth/error';
  const failureDetail =
    preview?.failureDetail ??
    (query.get('detail')?.slice(0, 500) || 'Discord sign-in did not complete.');
  const lifetime = new AbortController();

  let configuration = $state.raw<Configuration | null>(preview?.configuration ?? null);
  let nodes = $state.raw<Node[] | null>(preview ? [] : null);
  let loading = $state(false);
  const notifications = notificationsFor(null);
  const feedback = retryNotices(() => notifications, 'signin');
  let nodeError = $state(false);
  let remember = $state(query.get('remember') === 'true');
  let showApiActions = $state(false);
  let tooltipDismissed = $state(false);
  let oauthNotice: NotificationHandle<MessagePatch> | undefined;

  $effect(() => {
    if (!oauthFailure || (oauthNotice && !notifications.hasNotification(oauthNotice.id))) return;
    oauthNotice = notifications.notify({
      id: oauthNotice?.id,
      title: 'Discord sign-in failed',
      tone: 'negative',
      message: failureDetail,
      preset: 'persistent',
      actions: [
        {
          kind: 'link',
          id: 'signin.retry',
          label: 'Retry',
          url: signInHref(configuration?.next_path ?? nextPath, remember),
          new_tab: false,
        },
      ],
    });
  });

  function showNodeTooltip(): void {
    tooltipDismissed = false;
  }

  async function loadConfiguration(): Promise<void> {
    if (loading || lifetime.signal.aborted) return;
    loading = true;
    try {
      const result = requireData(
        await api.GET('/api/signin/config', {
          params: { query: { next_path: nextPath } },
          signal: AbortSignal.any([lifetime.signal, AbortSignal.timeout(REQUEST_TIMEOUT_MS)]),
        }),
      );
      if (!lifetime.signal.aborted) {
        configuration = result;
        showApiActions = result.show_api_actions;
        feedback.clear('config');
      }
    } catch {
      if (!lifetime.signal.aborted)
        feedback.show(
          'config',
          'Unable to load sign-in options. Please try again.',
          loadConfiguration,
        );
    } finally {
      if (!lifetime.signal.aborted) loading = false;
    }
  }

  async function monitorNodes(): Promise<void> {
    let delay = NODE_REFRESH_MS;
    while (!lifetime.signal.aborted) {
      await waitForVisible(lifetime.signal);
      if (lifetime.signal.aborted) return;
      const visible = new AbortController();
      const onVisibilityChange = () => {
        if (document.hidden) visible.abort();
      };
      document.addEventListener('visibilitychange', onVisibilityChange);
      onVisibilityChange();
      const signal = AbortSignal.any([lifetime.signal, visible.signal]);
      try {
        try {
          const result = requireData(
            await api.GET('/api/signin/nodes', {
              signal: AbortSignal.any([signal, AbortSignal.timeout(REQUEST_TIMEOUT_MS)]),
            }),
          );
          if (lifetime.signal.aborted) return;
          if (!visible.signal.aborted) {
            nodes = result;
            nodeError = false;
            delay = NODE_REFRESH_MS;
          }
        } catch {
          if (lifetime.signal.aborted) return;
          if (!visible.signal.aborted) {
            nodeError = true;
            delay = Math.min(delay * 2, NODE_BACKOFF_LIMIT_MS);
          }
        }
        await pause(delay, signal);
      } finally {
        document.removeEventListener('visibilitychange', onVisibilityChange);
      }
    }
  }

  onMount(() => {
    if (preview?.configurationError)
      feedback.show(
        'config',
        'Unable to load sign-in options. Please try again.',
        loadConfiguration,
      );
    if (!preview) {
      void loadConfiguration();
      void monitorNodes();
    }
    return () => {
      lifetime.abort();
      oauthNotice?.dismiss();
    };
  });
</script>

<svelte:window
  onkeydown={(event) => {
    if (event.key === 'Escape') tooltipDismissed = true;
  }}
  onpointerdown={(event) => {
    if (!(event.target instanceof Element) || !event.target.closest('.node-status-wrap'))
      tooltipDismissed = true;
  }}
/>

<svelte:head>
  <title>{oauthFailure ? 'Discord sign-in failed' : 'Sign in'} · Yukibot</title>
</svelte:head>

{#snippet badgeAvatar(uri: string)}
  <img src={uri} alt="" width="34" height="34" loading="lazy" referrerpolicy="no-referrer" />
{/snippet}

<AppShell
  identity={null}
  currentPage="/auth/signin"
  showHeader={false}
  notificationCenter={notifications}
>
  <div class="signin-page">
    <section
      class="page-hero panel-stack signin-panel"
      aria-labelledby="signin-title"
      aria-busy={loading}
    >
      <div class="signin-heading panel-heading">
        <h1 id="signin-title">
          {configuration?.mode === 'unavailable' ? 'Login Unavailable' : 'Yukibot Login'}
        </h1>
        <p>
          {configuration?.mode === 'development'
            ? 'Choose a permission level to sign in'
            : configuration?.mode === 'unavailable'
              ? 'Configure Discord OAuth to enable sign-in.'
              : 'Sign in with Discord to manage game servers and use dashboard tools'}
        </p>
      </div>

      {#if !configuration}
        {#if loading}<p role="status">Loading sign-in options…</p>{/if}
      {:else if configuration.mode === 'unavailable'}
        <div class="notice">
          <span class="badge">Setup Required</span>
          <p>Callback URL</p>
          <code>{configuration.callback_url}</code>
        </div>
      {:else}
        <form
          method="get"
          action={configuration.mode === 'development' ? '/auth/dev-login' : '/auth/login'}
          class="signin-form"
        >
          <input type="hidden" name="next_path" value={configuration.next_path} />
          <div>
            <label class="check-label">
              <input
                type="checkbox"
                name="remember"
                value="true"
                bind:checked={remember}
                aria-describedby="remember-help"
              />
              Remember me
            </label>
            <p id="remember-help" class="remember-help">
              Stay signed in for 30 days. Use only on a private device.
            </p>
          </div>
          {#if configuration.mode === 'development'}
            <fieldset class="development-options">
              <legend>Sign in as</legend>
              <div class="signin-actions development-actions action-group">
                {#each configuration.development_levels as level (level.name)}
                  <button
                    type="submit"
                    name="level"
                    value={level.name}
                    aria-label={`Sign in ${level.label}`}>{level.label}</button
                  >
                {/each}
              </div>
              <label class="check-label api-option">
                <input type="checkbox" bind:checked={showApiActions} />
                Show API pill on app lists
              </label>
              <input type="hidden" name="show_api_actions" value={String(showApiActions)} />
            </fieldset>
          {:else}
            <div class="signin-actions action-group">
              <button type="submit" class="primary"
                ><Icon name="log-in" />Sign in with Discord</button
              >
            </div>
          {/if}
        </form>
      {/if}

      {#if configuration?.mode === 'discord'}
        <p class="authentication-note">
          Discord handles authentication. Yukibot only requests your identity and never receives
          your password.
        </p>
      {/if}
    </section>

    {#if configuration}
      <section class="panel panel-stack signin-information" aria-labelledby="administrator-title">
        <div class="administrator-heading panel-heading">
          <h2 id="administrator-title">Need access?</h2>
          <p class="heading-meta">Contact an administrator.</p>
        </div>
        {#if configuration.administrator_groups.length}
          <dl class="administrator-grid">
            {#each configuration.administrator_groups as group (group.label)}
              <dt>{group.label}</dt>
              <dd>
                {#each group.administrators as administrator}
                  <span class="signin-badge">
                    {#if administrator.avatar_uri}
                      {@render badgeAvatar(administrator.avatar_uri)}
                    {/if}
                    <span class="badge-label">{administrator.display_name}</span>
                  </span>
                {:else}
                  <span>None listed</span>
                {/each}
              </dd>
            {/each}
          </dl>
        {:else}
          <p>Administrator contacts are currently unavailable.</p>
        {/if}
      </section>
    {/if}

    <footer class="signin-footer">
      {#if nodeError || nodes === null || nodes.length > 0}
        <div class="node-statuses" role="group" aria-label="Node status">
          {#if nodeError}
            <span class="signin-badge"
              ><span class="badge-label">Node status unavailable</span></span
            >
          {:else if nodes === null}
            <span class="signin-badge"><span class="badge-label">Checking node status…</span></span>
          {:else}
            {#each nodes as node, index (node.name)}
              {@const status = nodePresentation[node.state]}
              <span class="node-status-wrap">
                <button
                  type="button"
                  class="signin-badge node-status"
                  class:node-down={node.state === 'down'}
                  class:node-degraded={node.state === 'degraded'}
                  class:node-checking={node.state === 'checking'}
                  aria-label={node.label}
                  aria-describedby={`${nodeTooltipId}-${index}`}
                  onpointerenter={showNodeTooltip}
                  onfocus={showNodeTooltip}
                  onclick={showNodeTooltip}
                >
                  {@render badgeAvatar(node.avatar_uri)}
                  <span class="badge-label">{node.label}</span>
                  <span class="node-status-icon"><Icon name={status.icon} /></span>
                </button>
                <span
                  class="node-tooltip"
                  class:tooltip-dismissed={tooltipDismissed}
                  id={`${nodeTooltipId}-${index}`}
                  role="tooltip">{status.label}</span
                >
              </span>
            {/each}
          {/if}
        </div>
      {/if}
      {#if configuration}
        <nav class="signin-links" aria-label="Project information">
          {#each configuration.information_links as link}
            <a
              href={link.href}
              target={link.new_tab ? '_blank' : undefined}
              rel={link.new_tab ? 'noopener noreferrer' : undefined}>{link.label}</a
            >
          {/each}
          {#if configuration.dev_previews_href}
            <a href={configuration.dev_previews_href}>Dev Previews</a>
          {/if}
        </nav>
      {/if}
    </footer>
  </div>
</AppShell>

<style>
  .signin-page {
    width: 100%;
    max-width: 520px;
    margin-inline: auto;
  }
  .signin-page,
  .signin-panel,
  .signin-form,
  .signin-information,
  .signin-footer {
    display: grid;
    gap: var(--layout-gap);
    align-content: start;
  }
  .signin-heading {
    display: block;
  }
  .signin-heading p {
    padding: 0 var(--panel-padding) 12px;
  }
  p {
    font-size: 0.8rem;
    line-height: 1.6;
  }
  .signin-heading p,
  .signin-information p,
  .remember-help,
  .authentication-note,
  dd,
  dt {
    color: var(--mod-muted);
  }
  .node-statuses,
  .signin-links,
  dd {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 8px;
  }
  .signin-badge {
    display: inline-flex;
    align-items: stretch;
    min-height: 36px;
    max-width: 100%;
    border: 1px solid var(--mod-border);
    background: var(--mod-card);
    color: var(--mod-text);
    font-size: 0.75rem;
    line-height: 1.5;
  }
  .node-down {
    --node-status-border: var(--mod-negative);
  }
  .node-degraded {
    --node-status-border: var(--mod-warning);
  }
  .node-checking {
    --node-status-border: var(--mod-info);
  }
  .node-statuses {
    justify-content: center;
  }
  .node-status-wrap {
    position: relative;
    display: inline-flex;
    max-width: 100%;
  }
  .node-status {
    border-top: 3px solid var(--node-status-border, var(--mod-border));
    padding: 0;
    font-weight: 400;
    white-space: normal;
    cursor: help;
  }
  .node-status:hover {
    background: var(--mod-card);
    border-color: var(--mod-border);
    border-top-color: var(--node-status-border, var(--mod-border));
  }
  .node-status .badge-label {
    padding-right: 0;
  }
  .node-status-icon {
    display: grid;
    place-items: center;
    width: 32px;
    flex-shrink: 0;
    color: var(--mod-muted);
  }
  .node-tooltip {
    position: absolute;
    bottom: calc(100% + 8px);
    left: 50%;
    transform: translateX(-50%);
    z-index: 5;
    width: max-content;
    padding: 6px 10px;
    border: 1px solid var(--mod-border-hot);
    background: var(--mod-card-2);
    color: var(--mod-text);
    font-size: 0.75rem;
    white-space: nowrap;
    visibility: hidden;
  }
  .node-tooltip::after {
    content: '';
    position: absolute;
    top: 100%;
    left: 0;
    right: 0;
    height: 8px;
  }
  .node-status-wrap:is(:hover, :focus-within) .node-tooltip:not(.tooltip-dismissed) {
    visibility: visible;
  }
  .signin-actions button {
    width: 100%;
    min-height: 48px;
    white-space: normal;
  }
  .check-label {
    min-height: var(--control-height);
    cursor: pointer;
  }
  .remember-help {
    margin-left: 24px;
    font-size: 0.75rem;
  }
  .development-options {
    min-width: 0;
    margin: 0;
    padding: 0;
    border: 0;
  }
  .development-options legend {
    margin-bottom: 8px;
    padding: 0;
    color: var(--mod-muted);
    font-size: 0.75rem;
  }
  .development-actions {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
  .development-actions > button {
    border: 0;
    box-shadow: inset -1px -1px var(--mod-border);
  }
  .api-option {
    margin-top: 8px;
    color: var(--mod-muted);
    font-size: 0.75rem;
  }
  .authentication-note {
    padding-top: var(--layout-gap);
    border-top: 1px solid var(--mod-border);
    font-size: 0.75rem;
  }
  .signin-footer {
    padding-inline: var(--panel-padding);
    gap: 8px;
  }
  .administrator-heading {
    display: flex;
    align-items: center;
    gap: 0;
  }
  .administrator-grid {
    display: grid;
    grid-template-columns: 3rem minmax(0, 1fr);
    align-items: center;
    gap: 8px 12px;
    margin: 0;
  }
  dd {
    margin: 0;
    font-size: 0.8rem;
  }
  dt {
    font-size: 0.75rem;
    font-weight: 600;
  }
  .badge-label {
    display: flex;
    align-items: center;
    min-width: 0;
    padding: 4px 8px;
  }
  .signin-badge img {
    width: 34px;
    height: 34px;
    align-self: center;
    flex-shrink: 0;
    object-fit: cover;
  }
  .signin-links a {
    display: inline-flex;
    align-items: center;
    min-height: var(--control-height);
    padding: 4px 0;
    font-size: 0.75rem;
    color: var(--mod-muted);
  }
  .signin-links a:hover {
    color: var(--mod-accent-text);
    text-decoration: underline;
    text-underline-offset: 3px;
  }
  nav.signin-links {
    gap: 8px 20px;
  }
  .notice {
    display: grid;
    gap: 12px;
  }
</style>
