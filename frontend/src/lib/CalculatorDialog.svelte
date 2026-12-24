<script module lang="ts">
  import { tick } from 'svelte';

  export const calculatorDebounceMs = 150;

  /** Reject the entire edit before native maxlength can truncate a pasted calculation. */
  export function expressionInput(maxlength: number, report: (issue?: string) => void) {
    return {
      maxlength,
      onbeforeinput(event: InputEvent & { currentTarget: HTMLInputElement }) {
        const { currentTarget: input, data } = event;
        if (!data) return;
        const selected = (input.selectionEnd ?? 0) - (input.selectionStart ?? 0);
        if (input.value.length - selected + data.length <= maxlength) return;
        event.preventDefault();
        report(`Edit rejected. Use at most ${maxlength} characters.`);
      },
      oninput: () => report(),
    };
  }

  /** A settings write temporarily disables the focused control. Respect focus moved meanwhile. */
  export async function restoreFocus(control: Element | null) {
    await tick();
    if (
      control instanceof HTMLElement &&
      control.isConnected &&
      document.activeElement === document.body
    )
      control.focus();
  }
</script>

<script lang="ts">
  import type { Snippet } from 'svelte';
  import Dialog from './Dialog.svelte';
  import Icon, { type IconName } from './Icon.svelte';
  import { errorMessage, sessionExpired } from './api';
  import { signInHref } from './signin';

  let {
    title,
    icon,
    reset,
    onclose,
    busy = false,
    failure,
    retry,
    retryLabel = 'Retry',
    status,
    children,
  }: {
    title: string;
    icon: IconName;
    reset?: () => void;
    onclose: () => void;
    busy?: boolean;
    failure?: unknown;
    retry: () => void;
    retryLabel?: string;
    status?: Snippet;
    children: Snippet;
  } = $props();

  let retryButton = $state<HTMLButtonElement>();
  $effect(() => {
    if (!retryButton || busy) return;
    if (document.activeElement === document.body) retryButton.focus();
    retryButton.closest('.notice')?.scrollIntoView({ block: 'nearest' });
  });
</script>

<Dialog
  {title}
  {busy}
  expandable
  flush
  outsideScrollbar
  closeOnBackdrop
  {onclose}
  --dialog-title-basis={status ? '0px' : undefined}
>
  {#snippet headerStart()}
    <span class="utility-icon"><Icon name={icon} /></span>
  {/snippet}
  {#snippet headerActions()}
    {@render status?.()}
    <button disabled={!reset || busy} aria-label="Reset" onclick={reset}>
      <Icon name="undo" /><span class="reset-label">Reset</span>
    </button>
  {/snippet}
  {#if failure}
    <div class="notice error" role="alert">
      <span>{errorMessage(failure)}</span>
      {#if sessionExpired(failure)}
        <a href={signInHref(location.pathname + location.search)} target="_blank" rel="noopener"
          >Sign in</a
        >
      {/if}
      <button bind:this={retryButton} disabled={busy} onclick={retry}>{retryLabel}</button>
    </div>
  {/if}
  {@render children()}
</Dialog>

<style>
  .utility-icon {
    display: grid;
    align-items: center;
    color: var(--mod-accent-text);
    padding-left: var(--panel-padding);
    margin-right: -6px;
  }
  .utility-icon :global(svg) {
    width: 20px;
    height: 20px;
  }
  .notice {
    display: flex;
    flex-wrap: wrap;
    gap: 12px;
    align-items: center;
    padding: 12px;
  }
  .notice span {
    flex: 1 1 14rem;
  }
  @media (max-width: 405px) {
    .reset-label,
    .utility-icon {
      display: none;
    }
  }
</style>
