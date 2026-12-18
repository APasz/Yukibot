<script lang="ts">
  import type { Snippet } from 'svelte';
  import type { Deployment, Identity } from './types';
  import Icon from './Icon.svelte';
  import NotificationHost from './notifications/NotificationHost.svelte';
  import { notificationsFor } from './notifications/runtime';
  import type { NotificationCenter, NotificationView } from './notifications/center';
  import { USER_SETTINGS_PATH, settingsHref } from './user-settings';
  import type { components } from '../generated/api';
  let accountNav = $state<HTMLElement>();
  let shortcuts = $state<HTMLDivElement>();
  let utilities = $state<HTMLDetailsElement>();
  let buildInfo = $state<HTMLDivElement>();
  let buildInfoVisible = $state(false);
  let notificationBottomInset = $state(0);
  const buildTooltipId = $props.id();
  let {
    identity,
    deployment = null,
    children,
    currentPage = '/mod-web/network',
    signInHref,
    showHeader = true,
    notificationCenter,
    notificationContent,
  }: {
    identity: Identity | null;
    deployment?: Deployment | null;
    children: Snippet;
    currentPage?: string;
    signInHref?: string;
    showHeader?: boolean;
    notificationCenter?: NotificationCenter;
    notificationContent?: Snippet<[NotificationView]>;
  } = $props();
  const center = $derived(notificationCenter ?? notificationsFor(identity?.user_id ?? null));
  const deployedAt = $derived(
    deployment?.deployed_at
      ? new Date(deployment.deployed_at).toLocaleString(undefined, {
          dateStyle: 'medium',
          timeStyle: 'long',
        })
      : null,
  );

  $effect(() => {
    const style = document.documentElement.style;
    const previous = Object.entries(identity?.css_variables ?? {}).map(([name, value]) => {
      const original = [
        name,
        style.getPropertyValue(name),
        style.getPropertyPriority(name),
      ] as const;
      style.setProperty(name, value);
      return original;
    });
    return () => {
      for (const [name, value, priority] of previous) {
        if (value) style.setProperty(name, value, priority);
        else style.removeProperty(name);
      }
    };
  });

  $effect(() => {
    identity?.pinned_utilities;
    identity?.pinned_utilities_icon_only;
    const nav = accountNav;
    const pinned = shortcuts;
    if (!nav || !pinned) return;
    const links = Array.from(pinned.querySelectorAll<HTMLAnchorElement>('a'));
    let frame = 0;
    let active = true;

    const fitShortcuts = (): void => {
      frame = 0;
      const focused = document.activeElement;
      // Measure the full row before hiding overflow so shortcuts can return after a resize.
      for (const link of links) link.hidden = false;
      const right = pinned.getBoundingClientRect().right;
      const overflow = links.map((link) => ({
        link,
        hidden: link.getBoundingClientRect().right > right + 0.5,
      }));
      overflow.forEach(({ link, hidden }) => {
        link.hidden = hidden;
        if (link.hidden && link === focused) utilities?.querySelector('summary')?.focus();
      });
    };

    function schedule(): void {
      if (active && !frame) frame = requestAnimationFrame(fitShortcuts);
    }

    const observer = new ResizeObserver(schedule);
    observer.observe(nav);
    const account = nav.querySelector('.account-identity');
    if (account) observer.observe(account);
    void document.fonts.ready.then(schedule);
    fitShortcuts();
    return () => {
      active = false;
      cancelAnimationFrame(frame);
      observer.disconnect();
    };
  });

  function utilityHref(utility: components['schemas']['BrowserUtilityLink']): string {
    if (utility.href !== USER_SETTINGS_PATH) return utility.href;
    return currentSettingsHref();
  }

  function currentSettingsHref(): string {
    const { pathname, search, hash } = window.location;
    return settingsHref(pathname + search + hash);
  }

  function refreshSettingsLink(event: Event): void {
    const link = event.currentTarget;
    if (
      link instanceof HTMLAnchorElement &&
      link.origin === window.location.origin &&
      link.pathname === USER_SETTINGS_PATH
    )
      link.setAttribute('href', currentSettingsHref());
  }

  function closeMenu(): void {
    if (utilities) utilities.open = false;
  }

  function showBuildInfo(): void {
    buildInfoVisible = true;
  }

  function hideBuildInfo(): void {
    buildInfoVisible = false;
  }

  function leaveBuildInfo(event: PointerEvent): void {
    if (event.pointerType !== 'touch' && !buildInfo?.contains(document.activeElement))
      hideBuildInfo();
  }

  function blurBuildInfo(): void {
    if (!buildInfo?.matches(':hover')) hideBuildInfo();
  }
</script>

<svelte:window
  onkeydown={(event) => {
    if (event.key !== 'Escape') return;
    hideBuildInfo();
    if (utilities?.open) {
      closeMenu();
      utilities.querySelector('summary')?.focus();
    }
  }}
  onpointerdown={(event) => {
    if (!(event.target instanceof Node)) return;
    if (!utilities?.contains(event.target)) closeMenu();
    if (!buildInfo?.contains(event.target)) hideBuildInfo();
  }}
/>

<a class="skip-link" href="#main-content">Skip to content</a>
<div class="app-shell" style:padding-bottom={`${notificationBottomInset}px`}>
  {#if showHeader}
    <header class="site-header">
      <a class="brand" href="/mod-web" aria-label="Yukibot"
        ><span class="brand-symbol" aria-hidden="true">Y</span><span class="brand-name"
          >Yukibot</span
        ></a
      >
      <nav class="account-nav" aria-label="Account and utilities" bind:this={accountNav}>
        {#if identity}
          <div class="account-identity">
            <div class="account-details">
              <span class="account-name">{identity.display_name}</span>
              {#if identity.level_label}<span
                  class={`badge level-badge tone-${identity.level_tone}`}
                  >{identity.level_label}</span
                >{/if}
            </div>
            {#if identity.avatar_uri}<img
                class="account-avatar"
                src={identity.avatar_uri}
                alt={`${identity.display_name} avatar`}
                referrerpolicy="no-referrer"
              />{/if}
          </div>
        {/if}
        {#if !identity && signInHref}<a class="sign-in-link" href={signInHref}>Sign in</a>{/if}
        <button
          class="icon-button header-control"
          aria-label="Notification history"
          title="Notification history"
          onclick={() => center.openHistory()}><Icon name="history" /></button
        >
        {#if identity?.pinned_utilities?.length}
          <div class="account-shortcuts" aria-label="Pinned actions" bind:this={shortcuts}>
            {#each identity.pinned_utilities as utility}
              {@const iconOnly =
                identity.pinned_utilities_icon_only === true && utility.icon != null}
              <a
                class:icon-button={iconOnly}
                href={utilityHref(utility)}
                onpointerdown={refreshSettingsLink}
                oncontextmenu={refreshSettingsLink}
                onclick={refreshSettingsLink}
                target={utility.new_tab ? '_blank' : undefined}
                rel={utility.new_tab ? 'noopener' : undefined}
                aria-current={utility.href === currentPage ? 'page' : undefined}
                aria-label={iconOnly ? utility.label : undefined}
                title={iconOnly ? utility.label : undefined}
                >{#if utility.icon}<Icon
                    name={utility.icon}
                  />{/if}{#if !iconOnly}{utility.label}{/if}</a
              >
            {/each}
          </div>
        {/if}
        {#if identity?.utilities.length}
          <details class="utility-menu" bind:this={utilities}>
            <summary
              class="icon-button header-control"
              data-menu-side="south"
              aria-label="Utilities"
              title="Utilities"><Icon name="menu" /></summary
            >
            <div class="utility-menu-items">
              <span class="eyebrow">Utilities</span>
              {#each identity?.utilities ?? [] as utility}<a
                  href={utilityHref(utility)}
                  onpointerdown={refreshSettingsLink}
                  oncontextmenu={refreshSettingsLink}
                  onclick={(event) => {
                    refreshSettingsLink(event);
                    closeMenu();
                  }}
                  target={utility.new_tab ? '_blank' : undefined}
                  rel={utility.new_tab ? 'noopener' : undefined}
                  title={utility.new_tab ? 'Opens in a new tab' : undefined}
                  aria-current={utility.href === currentPage ? 'page' : undefined}
                  >{#if utility.icon}<Icon name={utility.icon} />{/if}{utility.label}</a
                >{/each}
            </div>
          </details>
        {/if}
      </nav>
    </header>
  {/if}
  <main id="main-content" tabindex="-1">{@render children()}</main>
  {#if deployment}
    {@const shortRevision = deployment.revision.slice(0, 7)}
    <footer class="build-footer" aria-label="Deployment">
      <div
        class="build-info"
        bind:this={buildInfo}
        role="group"
        aria-label="Build information"
        onpointerenter={showBuildInfo}
        onpointerleave={leaveBuildInfo}
      >
        <button
          class="build-chip"
          type="button"
          aria-label={`Build ${shortRevision}`}
          aria-describedby={buildTooltipId}
          onfocus={showBuildInfo}
          onblur={blurBuildInfo}
          onclick={showBuildInfo}><code>{shortRevision}</code></button
        >
        <div class="build-tooltip" id={buildTooltipId} role="tooltip" hidden={!buildInfoVisible}>
          <code>{deployment.revision}</code>
          {#if deployment.version}<span>{deployment.version}</span>{/if}
          {#if deployedAt}<span
              >Deployed <time datetime={deployment.deployed_at ?? undefined}>{deployedAt}</time
              ></span
            >{/if}
        </div>
      </div>
    </footer>
  {/if}
</div>
{#key center}<NotificationHost
    {center}
    content={notificationContent}
    onBottomInsetChange={(inset) => (notificationBottomInset = inset)}
  />{/key}

<style>
  .app-shell {
    display: flex;
    flex-direction: column;
    min-height: 100dvh;
  }
  .build-footer {
    position: relative;
    display: flex;
    justify-content: flex-end;
    margin-top: auto;
    padding-bottom: 12px;
  }
  .build-info {
    max-width: 100%;
  }
  .build-chip {
    min-height: 26px;
    padding: 2px 8px;
    border-color: var(--mod-border);
    background: var(--mod-card);
    color: var(--mod-muted);
    font-size: 0.7rem;
    font-weight: 400;
  }
  .build-tooltip {
    position: absolute;
    bottom: calc(100% + 8px);
    right: 0;
    z-index: 10;
    display: grid;
    gap: 6px;
    width: max-content;
    max-width: min(420px, 100%);
    padding: 12px;
    border: 1px solid var(--mod-border-hot);
    background: var(--mod-card);
    color: var(--mod-muted);
    font-size: 0.75rem;
  }
  .build-tooltip code {
    color: var(--mod-text);
  }
  .build-tooltip::after {
    content: '';
    position: absolute;
    top: 100%;
    left: 0;
    right: 0;
    height: 8px;
  }
  .sign-in-link {
    font-size: 0.8rem;
    font-weight: 700;
    white-space: nowrap;
  }
</style>
