<script lang="ts">
  import type { Snippet } from 'svelte';
  import { tooltipText } from './tooltips';

  let {
    tooltip,
    href,
    newTab = false,
    label,
    children,
    class: className,
    tone,
    style,
  }: {
    class: string;
    tone?: 'negative' | 'warning' | 'neutral';
    style?: string;
    href?: string;
    newTab?: boolean;
    tooltip: string | Snippet;
    label?: string;
    children: Snippet;
  } = $props();

  const id = $props.id();
  const accessibleName = $derived(
    label ?? (!href && typeof tooltip === 'string' ? tooltip : undefined),
  );
</script>

<svelte:element
  this={href ? 'a' : 'button'}
  role={href ? 'link' : 'button'}
  {href}
  target={href && newTab ? '_blank' : undefined}
  rel={href && newTab ? 'noopener noreferrer' : undefined}
  type={href ? undefined : 'button'}
  class={className}
  data-tone={tone}
  {style}
  data-tooltip-id={id}
  aria-label={accessibleName}
  aria-describedby={accessibleName !== tooltip ? id : undefined}
  >{@render children()}</svelte:element
>
<span {id} class="tooltip" role="tooltip" popover="hint">
  {#if typeof tooltip === 'string'}{tooltipText(tooltip)}{:else}{@render tooltip()}{/if}
</span>
