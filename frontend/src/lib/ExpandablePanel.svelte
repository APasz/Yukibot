<script lang="ts">
  import type { Snippet } from 'svelte';
  import Icon from './Icon.svelte';

  let { title, tools, children }: { title: string; tools?: Snippet; children: Snippet } = $props();
  let expanded = $state(false);
  let dialog: HTMLDialogElement;
  let section: HTMLElement;
  let content: HTMLDivElement;
  let toggle: HTMLButtonElement;

  function expand(): void {
    section.style.minHeight = `${section.getBoundingClientRect().height}px`;
    // Move the existing subtree so inspection, disclosures and focus survive expansion.
    dialog.append(content);
    expanded = true;
    dialog.showModal();
  }

  function close(): void {
    section.append(content);
    expanded = false;
    section.style.removeProperty('min-height');
    toggle.focus();
  }
</script>

<section class="panel timeline-panel" bind:this={section} aria-label={title}>
  <div bind:this={content}>
    <div class="section-heading panel-heading">
      <h2>{title}</h2>
      <div class="panel-tools panel-actions action-group">
        {#if tools}{@render tools()}{/if}
        <button
          bind:this={toggle}
          class="icon-button"
          aria-label={expanded
            ? `Close expanded ${title.toLowerCase()}`
            : `Expand ${title.toLowerCase()}`}
          title={expanded
            ? `Close expanded ${title.toLowerCase()}`
            : `Expand ${title.toLowerCase()}`}
          onclick={() => (expanded ? dialog.close() : expand())}
        >
          <Icon name={expanded ? 'close' : 'expand'} />
        </button>
      </div>
    </div>
    {@render children()}
  </div>
</section>
<dialog class="panel expanded-panel" bind:this={dialog} onclose={close} aria-label={title}></dialog>
