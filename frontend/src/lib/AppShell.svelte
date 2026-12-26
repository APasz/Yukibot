<script lang="ts">
  import type { Snippet } from 'svelte';
  import { SvelteMap } from 'svelte/reactivity';
  import type { Deployment, Identity } from './types';
  import type { SettingsSaved } from './user-settings';
  import Dialog from './Dialog.svelte';
  import Icon from './Icon.svelte';
  import TooltipControl from './TooltipControl.svelte';
  import NotificationHost from './notifications/NotificationHost.svelte';
  import { watchTransfers } from './transfers';
  import { notificationsFor, provideNotificationBar } from './notifications/runtime';
  import type { NotificationCenter, NotificationView } from './notifications/center';

  type Utility = Identity['utilities'][number];
  const calculators = {
    standard_drinks: () => import('./standard-drinks/StandardDrinksDialog.svelte'),
    currency: () => import('./currency/CurrencyDialog.svelte'),
    discord_time: () => import('./discord-time/DiscordTimeDialog.svelte'),
    unit_converter: () => import('./units/UnitConverterDialog.svelte'),
  } satisfies Record<NonNullable<Utility['dialog']>, () => Promise<unknown>>;

  let accountNav = $state<HTMLElement>();
  let shortcuts = $state<HTMLDivElement>();
  let utilities = $state<HTMLDetailsElement>();
  let activeDialog = $state.raw<Utility>();
  let buildInfo = $state<HTMLDivElement>();
  let buildInfoVisible = $state(false);
  let notificationBottomInset = $state(0);
  const actionBars = new SvelteMap<HTMLDialogElement | null, HTMLElement>();
  provideNotificationBar((bar) => {
    const owner = bar.closest('dialog');
    actionBars.set(owner, bar);
    return () => {
      if (actionBars.get(owner) === bar) actionBars.delete(owner);
    };
  });
  const shellId = $props.id();
  const buildTooltipId = `${shellId}-build`;
  const pageTitleId = `${shellId}-page-title`;
  let {
    identity,
    deployment = null,
    children,
    currentPage = '/mod-web/network',
    signInHref,
    showHeader = true,
    connectHeader = false,
    pageTitle,
    notificationCenter,
    notificationContent,
    liveTransfers = true,
    actionBar,
    onSettingsSaved,
  }: {
    identity: Identity | null;
    deployment?: Deployment | null;
    children?: Snippet;
    currentPage?: string;
    signInHref?: string;
    showHeader?: boolean;
    connectHeader?: boolean;
    pageTitle?: string;
    notificationCenter?: NotificationCenter;
    notificationContent?: Snippet<[NotificationView]>;
    liveTransfers?: boolean;
    actionBar?: HTMLElement;
    onSettingsSaved?: SettingsSaved;
  } = $props();
  const notificationBar = $derived(actionBars.get(null) ?? actionBar);
  let avatarUri = $derived(identity?.avatar_uri);
  const accountId = $derived(identity?.user_id ?? null);
  const center = $derived(notificationCenter ?? notificationsFor(accountId));
  $effect(() => {
    if (liveTransfers && accountId && center.ownerId === accountId) return watchTransfers(center);
  });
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
      const root = nav.getRootNode();
      const focused = root instanceof ShadowRoot ? root.activeElement : document.activeElement;
      // Measure the full row before hiding overflow so shortcuts can return after a resize.
      for (const link of links) {
        if (link.hidden) link.hidden = false;
      }
      const right = pinned.getBoundingClientRect().right;
      let overflow = false;
      for (const link of links) {
        overflow ||= link.getBoundingClientRect().right > right + 0.5;
        if (!overflow) continue;
        link.hidden = true;
        if (link === focused) utilities?.querySelector('summary')?.focus();
      }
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

  function closeMenu(): void {
    if (utilities?.open) utilities.open = false;
  }

  function openUtility(
    event: MouseEvent & { currentTarget: HTMLAnchorElement },
    utility: Utility,
  ): void {
    closeMenu();
    if (
      !utility.dialog ||
      event.button !== 0 ||
      event.ctrlKey ||
      event.metaKey ||
      event.shiftKey ||
      event.altKey
    )
      return;
    event.preventDefault();
    if (utilities?.contains(event.currentTarget)) utilities.querySelector('summary')?.focus();
    activeDialog = utility;
  }

  $effect(() => {
    if (!showHeader || !identity) return;
    const url = new URL(window.location.href);
    // Starlette resolves repeated query parameters to the last value.
    const requested = url.searchParams.getAll('utility').at(-1);
    if (!requested) return;
    const utility = identity.utilities.find((link) => link.dialog === requested);
    if (!utility) return;
    activeDialog = utility;
    url.searchParams.delete('utility');
    history.replaceState(history.state, '', url);
  });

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
    const path = event.composedPath();
    if (!utilities || !path.includes(utilities)) closeMenu();
    if (!buildInfo || !path.includes(buildInfo)) hideBuildInfo();
  }}
/>

{#snippet utilityLink(utility: Utility, pinned: boolean)}
  {@const iconOnly = pinned && identity?.pinned_utilities_icon_only && utility.icon != null}
  <a
    class:icon-button={iconOnly}
    href={utility.href}
    onclick={(event) => openUtility(event, utility)}
    aria-haspopup={utility.dialog ? 'dialog' : undefined}
    target={utility.new_tab ? '_blank' : undefined}
    rel={utility.new_tab ? 'noopener' : undefined}
    aria-current={utility.href === currentPage ? 'page' : undefined}
    aria-label={iconOnly ? utility.label : undefined}
    title={iconOnly ? utility.label : utility.new_tab ? 'Opens in a new tab' : undefined}
  >
    {#if utility.icon}<Icon name={utility.icon} />{/if}
    {#if !iconOnly}{utility.label}{/if}
  </a>
{/snippet}

{#if children}<a class="skip-link" href="#main-content">Skip to content</a>{/if}
<div
  class="app-shell"
  class:header-only={!children}
  class:connected={showHeader && connectHeader}
  style:padding-bottom={notificationBar ? undefined : `${notificationBottomInset}px`}
  style:--notification-clearance={notificationBar && notificationBottomInset
    ? `calc(${notificationBottomInset}px + var(--notification-inset))`
    : undefined}
>
  {#if showHeader}
    <header class="site-header">
      <div class="header-location">
        <a class="brand" href="/mod-web" aria-label="Yukibot"
          ><span class="brand-symbol" aria-hidden="true">Y</span><span class="brand-name"
            >Yukibot</span
          ></a
        >
        {#if pageTitle}
          <span class="header-separator" aria-hidden="true">/</span>
          <h1 class="header-page-title" id={pageTitleId}>{pageTitle}</h1>
        {/if}
      </div>
      <nav class="account-nav" aria-label="Account and utilities" bind:this={accountNav}>
        {#if identity}
          {@const discord = identity.discord_name ?? identity.display_name}
          {@const alias = identity.display_alias}
          <TooltipControl
            class="account-identity"
            label={identity.level_label ? `Account · ${identity.level_label}` : 'Account'}
            tooltip={alias && alias !== discord
              ? `Discord · ${discord}\nAlias · ${alias}`
              : discord}
            aboveOnTouch={identity.tooltip_above_on_touch_device}
          >
            {#if avatarUri}
              <img
                class="account-avatar"
                src={avatarUri}
                alt=""
                referrerpolicy="no-referrer"
                onerror={() => (avatarUri = null)}
              />
            {:else}
              <Icon name="badge" />
            {/if}
            {#if identity.level_label}
              <span class={`badge level-badge tone-${identity.level_tone}`}
                >{identity.level_label}</span
              >
            {/if}
          </TooltipControl>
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
              {@render utilityLink(utility, true)}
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
              {#each identity.utilities as utility}
                {@render utilityLink(utility, false)}
              {/each}
            </div>
          </details>
        {/if}
      </nav>
    </header>
  {/if}
  {#if children}
    <main
      id="main-content"
      tabindex="-1"
      aria-labelledby={showHeader && pageTitle ? pageTitleId : undefined}
    >
      {@render children()}
    </main>
  {/if}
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
{#if activeDialog?.dialog}
  {#await calculators[activeDialog.dialog]() then { default: Calculator }}
    <Calculator {onSettingsSaved} onclose={() => (activeDialog = undefined)} />
  {:catch}
    <Dialog title={activeDialog.label} onclose={() => (activeDialog = undefined)}>
      <p role="alert">Couldn’t load the calculator. Check your connection and reopen it.</p>
    </Dialog>
  {/await}
{/if}
{#key center}<NotificationHost
    {center}
    bottomBar={notificationBar}
    dialogBar={(dialog) => actionBars.get(dialog)}
    content={notificationContent}
    onBottomInsetChange={(inset) => (notificationBottomInset = inset)}
  />{/key}

<style>
  .connected > .site-header {
    border-bottom: 0;
  }
  .connected > main {
    padding-block-start: 0;
  }
  .app-shell {
    display: flex;
    flex-direction: column;
    min-height: 100dvh;
  }
  .app-shell.header-only {
    min-height: 0;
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
    display: inline-flex;
    align-items: center;
    min-height: var(--header-control-height);
    padding-inline: 12px;
    border-inline-start: 1px solid var(--mod-border);
    font-size: 0.8rem;
    font-weight: 700;
    white-space: nowrap;
  }
</style>
