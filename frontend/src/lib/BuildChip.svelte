<script lang="ts">
  import type { components } from '../generated/api';
  import Icon from './Icon.svelte';
  import TooltipControl from './TooltipControl.svelte';
  import type { Deployment } from './types';

  let {
    deployment,
    link,
  }: {
    deployment: Deployment;
    link?: components['schemas']['BrowserUtilityLink'];
  } = $props();

  const shortRevision = $derived(deployment.revision.slice(0, 7));
  const deployedAt = $derived(
    deployment.deployed_at
      ? new Date(deployment.deployed_at).toLocaleString(undefined, {
          dateStyle: 'medium',
          timeStyle: 'long',
        })
      : null,
  );
</script>

<TooltipControl
  class="build-chip"
  label={link?.label ?? `Build ${shortRevision}`}
  href={link?.href}
  newTab={link?.new_tab}
>
  {#if link}<Icon name="commit" />{/if}
  <code>{shortRevision}</code>
  {#snippet tooltip()}
    <span class="build-details">
      <code>{deployment.revision}</code>
      {#if deployment.version}<span>{deployment.version}</span>{/if}
      {#if deployedAt}
        <span
          >Deployed <time datetime={deployment.deployed_at ?? undefined}>{deployedAt}</time></span
        >
      {/if}
    </span>
  {/snippet}
</TooltipControl>

<style>
  .build-details {
    display: grid;
    gap: 4px;
    color: var(--mod-muted);
  }
  .build-details code {
    color: var(--mod-text);
  }
</style>
