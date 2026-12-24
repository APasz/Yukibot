<script lang="ts">
  import { tick } from 'svelte';

  let { result, label }: { result: object | undefined; label: string } = $props();
  let manual = $state<HTMLInputElement>();
  let feedback = $state.raw<{ key: string; text: string; failed: boolean }>();
  let copying = false;

  $effect(() => {
    result;
    feedback = undefined;
  });

  $effect(() => {
    if (!feedback || feedback.failed) return;
    const timer = window.setTimeout(() => (feedback = undefined), 1600);
    return () => clearTimeout(timer);
  });

  export function copied(key: string) {
    return feedback?.key === key && !feedback.failed;
  }

  export async function copy(key: string, text: string) {
    if (copying || !result) return;
    const source = result;
    const focused = document.activeElement;
    copying = true;
    try {
      await navigator.clipboard.writeText(text);
      if (result === source) feedback = { key, text, failed: false };
    } catch {
      if (result !== source) return;
      feedback = { key, text, failed: true };
      await tick();
      if (document.activeElement === focused) manual?.select();
    } finally {
      copying = false;
    }
  }
</script>

{#if feedback?.failed}
  <label class="field-cell manual">
    <span class="field-label">Clipboard unavailable. Copy this {label} manually.</span>
    <input
      readonly
      bind:this={manual}
      value={feedback.text}
      onclick={(event) => event.currentTarget.select()}
    />
  </label>
{/if}
<span class="sr-only" role="status"
  >{feedback && !feedback.failed ? 'Copied ' + feedback.text : ''}</span
>

<style>
  .manual {
    border-top: 1px solid var(--mod-border);
  }
</style>
