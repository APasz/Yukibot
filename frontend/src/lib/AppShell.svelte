<script lang="ts">
  import { onMount, type Snippet } from 'svelte';
  import { installTooltips } from './tooltips';
  import { portalClock, providePortalClock } from './portal-clock';
  import { providePowerButtons } from './power-buttons';
  import { defaultPowerButtons } from '../generated/power-buttons';
  import { SvelteMap } from 'svelte/reactivity';
  import type { Deployment, Identity } from './types';
  import type { SettingsSaved } from './user-settings';
  import Avatar from './Avatar.svelte';
  import BuildChip from './BuildChip.svelte';
  import Dialog from './Dialog.svelte';
  import Icon from './Icon.svelte';
  import TooltipControl from './TooltipControl.svelte';
  import NotificationHost from './notifications/NotificationHost.svelte';
  import { watchTransfers } from './transfers';
  import {
    notificationsFor,
    provideNotificationBar,
    provideNotificationCenter,
  } from './notifications/runtime';
  import type { NotificationCenter, NotificationView } from './notifications/center';

  type Utility = Identity['utilities'][number];
  type PinnedUtility = Identity['pinned_utilities'][number];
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
  const pageTitleId = `${shellId}-page-title`;
  const accountNamesId = `${shellId}-account-names`;
  let {
    identity,
    deployment = null,
    children,
    currentPage = '/mod-web/network',
    signInHref,
    showHeader = true,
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
    pageTitle?: string;
    notificationCenter?: NotificationCenter;
    notificationContent?: Snippet<[NotificationView]>;
    liveTransfers?: boolean;
    actionBar?: HTMLElement;
    onSettingsSaved?: SettingsSaved;
  } = $props();
  const notificationBar = $derived(actionBars.get(null) ?? actionBar);
  const accountId = $derived(identity?.user_id ?? null);
  const center = $derived(notificationCenter ?? notificationsFor(accountId));
  provideNotificationCenter(() => center);
  const clock = $derived(portalClock(identity?.date_time));
  providePortalClock(() => clock);
  providePowerButtons(() => identity?.power_buttons ?? defaultPowerButtons);
  $effect(() => {
    if (liveTransfers && accountId && center.ownerId === accountId) return watchTransfers(center);
  });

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
    const nav = accountNav;
    const pinned = shortcuts;
    if (!nav || !pinned) return;
    const links = pinned.querySelectorAll('a');
    const firstLabelled = pinned.querySelector('a:has(.shortcut-label)');

    const fitShortcuts = (): void => {
      // Measure the full row before hiding overflow so shortcuts can return after a resize.
      pinned.classList.remove('compact');
      for (const link of links) {
        if (link.hidden) link.hidden = false;
      }
      const right = pinned.getBoundingClientRect().right + 0.5;
      // Keep labels whenever at least one shortcut fits at its full width.
      if (firstLabelled && firstLabelled.getBoundingClientRect().right > right)
        pinned.classList.add('compact');
      let overflow = false;
      for (const link of links) {
        overflow ||= link.getBoundingClientRect().right > right;
        if (!overflow) continue;
        if (link.matches(':focus')) utilities?.querySelector('summary')?.focus();
        link.hidden = true;
      }
    };

    // Only observe the permanent controls. Fitting the links does not resize either box.
    const observer = new ResizeObserver(fitShortcuts);
    observer.observe(nav);
    const account = nav.querySelector('.account-identity');
    if (account) observer.observe(account);
    document.fonts.addEventListener('loadingdone', fitShortcuts);
    return () => {
      document.fonts.removeEventListener('loadingdone', fitShortcuts);
      observer.disconnect();
    };
  });

  function closeMenu(): void {
    if (utilities?.open) utilities.open = false;
  }

  function utilityAttributes(utility: Utility) {
    return {
      href: utility.href,
      onclick: (event: MouseEvent) => openUtility(event, utility),
      'aria-haspopup': utility.dialog ? 'dialog' : undefined,
      'aria-current': utility.href === currentPage ? 'page' : undefined,
    } as const;
  }

  function openUtility(event: MouseEvent, utility: Utility): void {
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
    if (event.currentTarget instanceof Node && utilities?.contains(event.currentTarget))
      utilities.querySelector('summary')?.focus();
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

  onMount(() =>
    installTooltips(`${shellId}-tooltip`, () => identity?.tooltip_above_on_touch_device ?? true),
  );
</script>

<svelte:window
  onkeydown={(event) => {
    if (event.key !== 'Escape') return;
    if (utilities?.open) {
      closeMenu();
      utilities.querySelector('summary')?.focus();
    }
  }}
  onpointerdown={(event) => {
    const path = event.composedPath();
    if (!utilities || !path.includes(utilities)) closeMenu();
  }}
/>

{#snippet utilityLink(utility: Utility | PinnedUtility)}
  {@const pinned = 'icon_only' in utility && utility.icon != null}
  {@const iconOnly = pinned && utility.icon_only}
  <a
    class:icon-button={iconOnly}
    {...utilityAttributes(utility)}
    target={utility.new_tab ? '_blank' : undefined}
    rel={utility.new_tab ? 'noopener' : undefined}
    aria-label={pinned ? utility.label : undefined}
    data-tooltip={iconOnly ? utility.label : utility.new_tab ? 'Opens in a new tab' : undefined}
  >
    {#if utility.icon}<Icon name={utility.icon} />{/if}
    {#if !iconOnly}<span class:shortcut-label={pinned}>{utility.label}</span>{/if}
  </a>
{/snippet}

{#if children}<a class="skip-link" href="#main-content">Skip to content</a>{/if}
<div
  class="app-shell"
  class:header-only={!children}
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
          {@const account = identity.level_label ? `Account · ${identity.level_label}` : 'Account'}
          {@const names =
            alias && alias !== discord ? `Discord · ${discord}\nAlias · ${alias}` : discord}
          {@const link = identity.avatar_link}
          <TooltipControl
            class="account-identity"
            {...link && utilityAttributes(link)}
            newTab={link?.new_tab}
            label={link ? `${account} · ${link.label}` : account}
            aria-describedby={accountNamesId}
          >
            {#snippet tooltip()}
              <span id={accountNamesId}>{names}</span>{#if link}{`\n→ ${link.label}`}{/if}
            {/snippet}
            <Avatar class="account-avatar" src={identity.avatar_uri}>
              <Icon name="badge" />
            </Avatar>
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
          onclick={() => center.openHistory()}><Icon name="history" /></button
        >
        {#if identity?.pinned_utilities?.length}
          <div class="account-shortcuts" aria-label="Pinned actions" bind:this={shortcuts}>
            {#each identity.pinned_utilities as utility}
              {@render utilityLink(utility)}
            {/each}
          </div>
        {/if}
        {#if identity?.utilities.length}
          <details class="utility-menu" bind:this={utilities}>
            <summary
              class="icon-button header-control"
              data-menu-side="south"
              aria-label="Utilities"><Icon name="menu" /></summary
            >
            <div class="utility-menu-items">
              <span class="eyebrow">Utilities</span>
              {#each identity.utilities as utility}
                {@render utilityLink(utility)}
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
    <footer class="build-footer" aria-label="Deployment">
      <div class="build-info" role="group" aria-label="Build information">
        <BuildChip {deployment} />
      </div>
    </footer>
  {/if}
</div>
{#if activeDialog?.dialog && accountId}
  {#key accountId}
    {#await calculators[activeDialog.dialog]() then { default: Calculator }}
      <Calculator {accountId} {onSettingsSaved} onclose={() => (activeDialog = undefined)} />
    {:catch}
      <Dialog title={activeDialog.label} onclose={() => (activeDialog = undefined)}>
        <p role="alert">Couldn’t load the calculator. Check your connection and reopen it.</p>
      </Dialog>
    {/await}
  {/key}
{/if}
{#key center}<NotificationHost
    {center}
    bottomBar={notificationBar}
    dialogBar={(dialog) => actionBars.get(dialog)}
    content={notificationContent}
    onBottomInsetChange={(inset) => (notificationBottomInset = inset)}
  />{/key}

<style>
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
  .app-shell :global(.build-chip + .tooltip) {
    pointer-events: auto;
  }
  .build-info :global(.build-chip) {
    min-height: 26px;
    padding: 2px 8px;
    border-color: var(--mod-border);
    background: var(--mod-card);
    color: var(--mod-muted);
    font-size: 0.7rem;
    font-weight: 400;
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
