<script lang="ts">
  import type { Snippet } from 'svelte';
  import type { Identity } from './types';
  import Icon from './Icon.svelte';
  let utilities: HTMLDetailsElement;
  let {
    identity,
    children,
    currentPage = '/mod-web/network',
  }: { identity: Identity | null; children: Snippet; currentPage?: string } = $props();

  function closeMenu(): void {
    if (utilities) utilities.open = false;
  }
</script>

<svelte:window
  onkeydown={(event) => {
    if (event.key === 'Escape' && utilities?.open) {
      closeMenu();
      utilities.querySelector('summary')?.focus();
    }
  }}
  onpointerdown={(event) => {
    if (event.target instanceof Node && !utilities?.contains(event.target)) closeMenu();
  }}
/>

<a class="skip-link" href="#main-content">Skip to content</a>
<div class="app-shell">
  <header class="site-header">
    <a class="brand" href="/mod-web"
      ><span class="brand-symbol" aria-hidden="true">Y</span> Yukibot</a
    >
    <nav class="account-nav" aria-label="Account and utilities">
      {#if identity}
        <div class="account-identity">
          {#if identity.avatar_uri}<img
              class="account-avatar"
              src={identity.avatar_uri}
              alt={`${identity.display_name} avatar`}
              referrerpolicy="no-referrer"
            />{/if}
          <div class="account-details">
            <span class="account-name">{identity.display_name}</span>
            {#if identity.level_label}<span class={`badge level-badge tone-${identity.level_tone}`}
                >{identity.level_label}</span
              >{/if}
          </div>
        </div>
      {/if}
      <a class="icon-button" href="/mod-web" aria-label="Home" title="Home"><Icon name="home" /></a>
      <details class="utility-menu" bind:this={utilities}>
        <summary class="icon-button" aria-label="Utilities" title="Utilities"
          ><Icon name="menu" /></summary
        >
        <div class="utility-menu-items">
          <span class="eyebrow">Utilities</span>
          {#each identity?.utilities ?? [] as utility}<a
              href={utility.href}
              onclick={closeMenu}
              target={utility.new_tab ? '_blank' : undefined}
              rel={utility.new_tab ? 'noopener' : undefined}
              title={utility.new_tab ? 'Opens in a new tab' : undefined}
              aria-current={utility.href === currentPage ? 'page' : undefined}>{utility.label}</a
            >{/each}
        </div>
      </details>
    </nav>
  </header>
  <main id="main-content" tabindex="-1">{@render children()}</main>
</div>
