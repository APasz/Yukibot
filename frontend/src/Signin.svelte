<script lang="ts">
  import { onMount, untrack } from 'svelte';
  import type { components } from './generated/api';
  import AppShell from './lib/AppShell.svelte';
  import BuildChip from './lib/BuildChip.svelte';
  import Icon, { type IconName } from './lib/Icon.svelte';
  import SigninForm from './lib/SigninForm.svelte';
  import { api, requireData } from './lib/api';
  import { pause, waitForVisible } from './lib/async';
  import { signInHref } from './lib/signin';
  import { perch } from './lib/resident';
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

  function showConfigurationError() {
    feedback.show('config', 'Unable to load sign-in options. Please try again.', loadConfiguration);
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
        feedback.clear('config');
      }
    } catch {
      if (!lifetime.signal.aborted) showConfigurationError();
    } finally {
      if (!lifetime.signal.aborted) loading = false;
    }
  }

  async function monitorNodes(): Promise<void> {
    let delay = NODE_REFRESH_MS;
    while (!lifetime.signal.aborted) {
      await waitForVisible(lifetime.signal);
      if (lifetime.signal.aborted) return;
      if (document.hidden) continue;
      // One signal cancels both the request and the refresh timer when the tab goes away.
      const hidden = new AbortController();
      const signal = AbortSignal.any([lifetime.signal, hidden.signal]);
      document.addEventListener(
        'visibilitychange',
        () => {
          if (document.hidden) hidden.abort();
        },
        { signal },
      );
      while (!signal.aborted) {
        try {
          const result = requireData(
            await api.GET('/api/signin/nodes', {
              signal: AbortSignal.any([signal, AbortSignal.timeout(REQUEST_TIMEOUT_MS)]),
            }),
          );
          if (signal.aborted) break;
          nodes = result;
          nodeError = false;
          delay = NODE_REFRESH_MS;
        } catch {
          if (signal.aborted) break;
          nodeError = true;
          delay = Math.min(delay * 2, NODE_BACKOFF_LIMIT_MS);
        }
        await pause(delay, signal);
      }
    }
  }

  onMount(() => {
    if (preview?.configurationError) showConfigurationError();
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
        <div>
          <h1 id="signin-title">
            {configuration?.mode === 'unavailable' ? 'Login Unavailable' : 'Yukibot Login'}
          </h1>
          <p>
            {configuration?.mode === 'unavailable'
              ? 'Configure Discord OAuth to enable sign-in.'
              : 'Manage game servers and use dashboard tools'}
          </p>
        </div>
        <div class="resident" {@attach perch}></div>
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
        <SigninForm {configuration} bind:remember />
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
              {@const tooltipId = `node-status-${index}`}
              <span class="node-status-wrap">
                <button
                  type="button"
                  class="signin-badge node-status"
                  class:node-down={node.state === 'down'}
                  class:node-degraded={node.state === 'degraded'}
                  class:node-checking={node.state === 'checking'}
                  aria-label={node.label}
                  aria-describedby={tooltipId}
                  data-tooltip-id={tooltipId}
                >
                  {@render badgeAvatar(node.avatar_uri)}
                  <span class="badge-label">{node.label}</span>
                  <span class="node-status-icon"><Icon name={status.icon} /></span>
                </button>
                <span class="tooltip" popover="hint" id={tooltipId} role="tooltip"
                  >{status.label}</span
                >
              </span>
            {/each}
          {/if}
        </div>
      {/if}
      {#if configuration}
        <nav class="signin-links" aria-label="Project information">
          {#each configuration.information_links as link}
            {#if link.deployment}
              <BuildChip deployment={link.deployment} {link} />
            {:else}
              <a
                href={link.href}
                target={link.new_tab ? '_blank' : undefined}
                rel={link.new_tab ? 'noopener noreferrer' : undefined}
              >
                {#if link.icon}<Icon name={link.icon} />{/if}
                {link.label}
              </a>
            {/if}
          {/each}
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
  .signin-information,
  .signin-footer {
    display: grid;
    gap: var(--layout-gap);
    align-content: start;
  }
  .signin-heading {
    flex-wrap: nowrap;
  }
  .signin-panel {
    container-type: inline-size;
  }
  .signin-heading > div:first-child {
    padding-inline-end: 0;
  }
  @media (max-width: 380px) {
    h1 {
      font-size: clamp(1.5rem, 7.5vw, 1.75rem);
    }
  }
  .signin-heading p {
    margin-top: 8px;
    text-wrap: balance;
  }
  .resident {
    position: relative;
    align-self: end;
    width: clamp(96px, 30%, 144px);
    margin-right: 20px;
  }
  .resident :global(.yb-friend > button:hover:enabled) {
    background: transparent;
  }
  p {
    font-size: 0.8rem;
    line-height: 1.6;
  }
  .signin-heading p,
  .signin-information p,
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
  .node-statuses,
  .signin-links {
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
  .signin-footer {
    container-type: inline-size;
    padding-inline: var(--panel-padding);
    gap: 5px;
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
  .signin-links {
    gap: 0;
  }
  .signin-links :global(a) {
    position: relative;
    display: inline-flex;
    align-items: center;
    min-height: max(42px, var(--control-height));
    gap: 6px;
    padding-inline: 12px;
    font-size: 0.75rem;
    color: var(--mod-muted);
  }
  .signin-links :global(a ~ a)::before {
    content: '';
    position: absolute;
    inset-inline-start: 0;
    width: 1px;
    height: 13px;
    background: var(--mod-border-hot);
  }
  .signin-links :global(.icon) {
    width: 16px;
    height: 16px;
  }
  .signin-links :global(a:is(:hover, :focus-visible)) {
    color: var(--mod-accent-text-strong);
    text-decoration: underline;
    text-underline-offset: 4px;
  }
  .signin-links :global(a:is(:hover, :focus-visible) .icon) {
    color: var(--mod-accent-text);
  }
  @container (max-width: 345px) {
    .signin-links :global(a) {
      padding-inline: 7px;
      gap: 4px;
    }
    .signin-links :global(.icon) {
      width: 15px;
      height: 15px;
    }
  }
  .notice {
    display: grid;
    gap: 12px;
  }
</style>
