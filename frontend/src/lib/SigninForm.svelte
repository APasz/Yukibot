<script lang="ts">
  import { untrack } from 'svelte';
  import type { components } from '../generated/api';
  import EdgeLatch from './EdgeLatch.svelte';
  import Icon from './Icon.svelte';
  import { preventImplicitSubmit } from './gestures';
  import { observePopoverPosition, positionPanel } from './popover';

  let {
    configuration,
    remember = $bindable(),
  }: {
    configuration: components['schemas']['SignInConfiguration'];
    remember: boolean;
  } = $props();

  const id = $props.id();
  const development = $derived(configuration.mode === 'development');
  let showApiActions = $state(untrack(() => configuration.show_api_actions));
  let form: HTMLFormElement;
  let open = $state(false);

  function placePicker(picker: HTMLDivElement) {
    return observePopoverPosition(picker, form, () => positionPanel(picker, form, 'center'));
  }
</script>

<form bind:this={form} method="get" action={development ? '/auth/dev-login' : '/auth/login'}>
  <input type="hidden" name="next_path" value={configuration.next_path} />
  <EdgeLatch
    name="remember"
    label="Remember me"
    hint="Stay signed in for 30 days. Use only on a private device"
    bind:checked={remember}
  />
  {#if development}
    <button type="button" class="primary" popovertarget={id} aria-expanded={open}>
      <Icon name="log-in" />Sign in as…<Icon name="chevron-down" />
    </button>
    <div
      {id}
      class="action-menu picker"
      popover="auto"
      role="group"
      aria-label="Permission level"
      ontoggle={(event) => (open = event.newState === 'open')}
      {@attach open ? placePicker : undefined}
    >
      <div class="levels">
        {#each configuration.development_levels as level (level.name)}
          <button
            type="submit"
            name="level"
            value={level.name}
            aria-label={`Sign in ${level.label}`}>{level.label}</button
          >
        {/each}
      </div>
      <label class="check-label">
        <input type="checkbox" bind:checked={showApiActions} onkeydown={preventImplicitSubmit} />
        Show API pill on app lists
      </label>
      <input type="hidden" name="show_api_actions" value={String(showApiActions)} />
    </div>
  {:else}
    <button
      type="submit"
      class="primary"
      data-tooltip="Discord shares your identity with Yukibot, never your password"
    >
      <Icon name="discord" />Sign in with Discord
    </button>
  {/if}
</form>

<style>
  form {
    display: grid;
    grid-template-columns: clamp(142px, 37%, 186px) minmax(0, 1fr);
    min-height: 62px;
    font-size: 0.78125rem;
    background: var(--mod-accent-surface);
    border: 1px solid var(--mod-accent-border);
    --focus-outline-offset: -2px;
  }
  form:has(.primary:is(:hover, :focus-visible, [aria-expanded='true'])) {
    border-color: var(--mod-accent);
  }
  form .primary {
    padding-inline: 5px;
    border: 0;
    white-space: normal;
    text-wrap: balance;
    font-size: 0.875rem;
  }
  form .primary:is(:hover:enabled, [aria-expanded='true']) {
    background: var(--mod-accent-dark);
  }
  @container (max-width: 385px) {
    form {
      --latch-grip: 26px;
      font-size: 0.75rem;
    }
    form .primary {
      font-size: 0.8125rem;
      gap: 6px;
    }
  }
  @container (max-width: 325px) {
    form {
      --latch-grip: 24px;
      grid-template-columns: 120px minmax(0, 1fr);
      font-size: 0.71875rem;
    }
    form .primary {
      font-size: 0.78125rem;
    }
    .primary[popovertarget] :global(.icon:first-child) {
      display: none;
    }
  }
  @container (11rem <= width <= 285px) {
    form .primary[type='submit'] {
      flex-direction: column;
      gap: 2px;
    }
  }
  .picker {
    width: 100cqi;
    border-top: 2px solid var(--mod-accent);
  }
  .levels {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 1px;
    background: var(--mod-border);
  }
  @container (width < 11rem) {
    form {
      --latch-divider: 0 0 1px;
      grid-template-columns: minmax(0, 1fr);
    }
    .levels {
      grid-template-columns: repeat(2, minmax(0, 1fr));
    }
  }
  .levels button {
    border: 0;
    padding-inline: 4px;
    min-height: 44px;
    white-space: normal;
  }
  .levels button:hover {
    background: var(--mod-accent-surface);
  }
  .picker label {
    border-top: 1px solid var(--mod-border);
    padding-inline: 12px;
    min-height: 44px;
    cursor: pointer;
  }
</style>
