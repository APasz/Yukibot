<script lang="ts">
  import { onMount } from 'svelte';
  import type { components } from './generated/api';
  import AppShell from './lib/AppShell.svelte';
  import { api, requireData } from './lib/api';
  import { pause, waitForVisible } from './lib/async';
  import { signInHref } from './lib/signin';

  type Configuration = components['schemas']['SignInConfiguration'];
  type Node = components['schemas']['SignInNode'];
  const REQUEST_TIMEOUT_MS = 10_000;
  const NODE_REFRESH_MS = 15_000;
  const NODE_BACKOFF_LIMIT_MS = 60_000;
  const nodeLabels: Readonly<Record<Node['state'], string>> = {
    alive: 'Alive',
    down: 'Down',
    checking: 'Checking…',
  };
  const query = new URLSearchParams(window.location.search);
  const nextPath = query.get('next_path') ?? '/';
  const oauthFailure = window.location.pathname.replace(/\/+$/, '') === '/auth/error';
  const failureDetail = query.get('detail')?.slice(0, 500) || 'Discord sign-in did not complete.';
  const lifetime = new AbortController();

  let configuration = $state.raw<Configuration | null>(null);
  let nodes = $state.raw<Node[]>([]);
  let loading = $state(false);
  let configurationError = $state(false);
  let nodeError = $state(false);
  let remember = $state(query.get('remember') === 'true');
  let showApiActions = $state(false);

  async function loadConfiguration(): Promise<void> {
    if (loading || lifetime.signal.aborted) return;
    loading = true;
    configurationError = false;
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
      }
    } catch {
      if (!lifetime.signal.aborted) configurationError = true;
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
    void loadConfiguration();
    void monitorNodes();
    return () => lifetime.abort();
  });
</script>

<svelte:head>
  <title>{oauthFailure ? 'Discord sign-in failed' : 'Sign in'} · Yukibot</title>
</svelte:head>

<AppShell identity={null} currentPage="/auth/signin">
  <div class="signin-page">
    {#if oauthFailure}
      <section class="notice error" role="alert" aria-labelledby="signin-failure">
        <h2 id="signin-failure">Discord sign-in failed</h2>
        <p>Yukibot could not complete the Discord sign-in flow.</p>
        <p>{failureDetail}</p>
        <div class="signin-links">
          <a href={signInHref(configuration?.next_path ?? nextPath, remember)}>Try Again</a>
          <a href="/">Home</a>
        </div>
      </section>
    {/if}

    <section class="panel signin-panel" aria-labelledby="signin-title" aria-busy={loading}>
      <div class="signin-heading">
        <span class="eyebrow">
          {configuration?.mode === 'development' ? 'Development access' : 'Moderator access'}
        </span>
        <h1 id="signin-title">
          {configuration?.mode === 'unavailable' ? 'Sign-in unavailable' : 'Yukibot Web'}
        </h1>
        <p>
          {configuration?.mode === 'development'
            ? 'Choose a permission level to sign in.'
            : configuration?.mode === 'unavailable'
              ? 'Configure Discord OAuth to enable sign-in.'
              : 'Sign in with Discord to access mod tools.'}
        </p>
      </div>

      {#if configurationError}
        <div class="notice error" role="alert">
          <p>Unable to load sign-in options. Please try again.</p>
          <button onclick={loadConfiguration} disabled={loading}>Retry</button>
        </div>
      {:else if !configuration}
        <p role="status">Loading sign-in options…</p>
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
            <label class="checkbox-label">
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
              <div class="signin-actions development-actions">
                {#each configuration.development_levels as level (level.name)}
                  <button
                    type="submit"
                    name="level"
                    value={level.name}
                    aria-label={`Sign in ${level.label}`}>{level.label}</button
                  >
                {/each}
              </div>
              <label class="checkbox-label api-option">
                <input type="checkbox" bind:checked={showApiActions} />
                Show API pill on app lists
              </label>
              <input type="hidden" name="show_api_actions" value={String(showApiActions)} />
            </fieldset>
          {:else}
            <div class="signin-actions">
              <button type="submit" class="primary">Sign in with Discord</button>
            </div>
          {/if}
        </form>
      {/if}

      {#if configuration}
        <p class="authentication-note">
          Discord handles authentication. Yukibot only requests your identity and never receives
          your password.
        </p>
      {/if}
    </section>

    <div class="node-statuses" role="group" aria-label="Node status">
      {#if nodeError}
        <span class="node-status">Node status unavailable</span>
      {:else if nodes.length === 0}
        <span class="node-status">Checking node status…</span>
      {:else}
        {#each nodes as node (node.name)}
          <span
            class="node-status"
            class:node-alive={node.state === 'alive'}
            class:node-down={node.state === 'down'}
          >
            {node.label}: {nodeLabels[node.state]}
          </span>
        {/each}
      {/if}
    </div>

    {#if configuration}
      <div class="signin-information">
        <section class="administrator-section" aria-labelledby="administrator-title">
          <div class="administrator-heading">
            <h2 id="administrator-title">Need access?</h2>
            <p>Contact an administrator.</p>
          </div>
          {#if configuration.administrator_groups.length}
            <dl class="administrator-grid">
              {#each configuration.administrator_groups as group (group.label)}
                <dt>{group.label}</dt>
                <dd>
                  {#each group.administrators as administrator}
                    <span class="administrator">
                      {#if administrator.avatar_uri}
                        <img
                          src={administrator.avatar_uri}
                          alt=""
                          width="24"
                          height="24"
                          loading="lazy"
                          referrerpolicy="no-referrer"
                        />
                      {/if}
                      <span class="administrator-name">{administrator.display_name}</span>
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
      </div>
    {/if}
  </div>
</AppShell>

<style>
  .signin-page {
    width: 100%;
    max-width: 520px;
    margin-inline: auto;
    padding-top: clamp(8px, 3vh, 32px);
  }
  .signin-page,
  .signin-panel,
  .signin-form,
  .signin-information,
  .administrator-section {
    display: grid;
    gap: var(--layout-gap);
    align-content: start;
  }
  .signin-panel {
    padding: clamp(20px, 5vw, 32px);
    gap: 24px;
    border-top: 2px solid var(--mod-accent-border);
    background: linear-gradient(135deg, var(--mod-accent-wash), transparent 65%), var(--mod-card);
  }
  .signin-heading {
    display: grid;
    gap: 8px;
  }
  h1 {
    font-size: clamp(1.75rem, 5vw, 2rem);
  }
  h2 {
    font-size: 0.85rem;
  }
  p,
  dd,
  dt {
    color: var(--mod-muted);
    font-size: 0.8rem;
  }
  .node-statuses,
  .signin-actions,
  .signin-links,
  dd {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 8px;
  }
  .node-statuses {
    justify-content: center;
    gap: 8px 16px;
    font-size: 0.7rem;
    color: var(--mod-muted);
  }
  .node-status {
    display: inline-flex;
    align-items: center;
    gap: 6px;
  }
  .node-status::before {
    content: '';
    width: 5px;
    height: 5px;
    flex-shrink: 0;
    background: var(--mod-dim);
  }
  .node-alive::before {
    background: var(--mod-accent);
  }
  .node-down {
    color: var(--mod-negative-text);
  }
  .node-down::before {
    background: var(--mod-negative);
  }
  .signin-form {
    gap: 20px;
  }
  .signin-actions button {
    width: 100%;
    min-height: 48px;
    white-space: normal;
  }
  .checkbox-label {
    display: flex;
    gap: 10px;
    align-items: center;
    width: fit-content;
    min-height: 36px;
    color: var(--mod-text);
    font-size: 0.8rem;
    cursor: pointer;
  }
  .remember-help {
    margin-left: 26px;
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
  .api-option {
    margin-top: 8px;
    color: var(--mod-muted);
    font-size: 0.75rem;
  }
  .authentication-note {
    padding-top: 20px;
    border-top: 1px solid var(--mod-border);
    font-size: 0.75rem;
    line-height: 1.7;
  }
  .signin-information {
    padding: 8px clamp(0px, 2vw, 16px) 0;
    gap: 20px;
  }
  .administrator-section {
    gap: 12px;
  }
  .administrator-heading {
    display: flex;
    flex-wrap: wrap;
    align-items: baseline;
    gap: 4px 8px;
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
  }
  dt {
    font-size: 0.75rem;
    font-weight: 600;
  }
  .administrator {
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
  .administrator-name {
    display: flex;
    align-items: center;
    min-width: 0;
    padding: 4px 8px;
  }
  .administrator img {
    width: 34px;
    height: auto;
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
    justify-content: center;
    gap: 8px 20px;
    border-top: 1px solid var(--mod-border);
    padding-top: 8px;
  }
  .notice {
    display: grid;
    gap: 12px;
  }
  @media (max-width: 720px) {
    .checkbox-label {
      min-height: var(--control-height);
    }
  }
</style>
