<script module lang="ts">
  import Icon, { type IconName } from './Icon.svelte';
  import { softwareNames, type ServerSoftware, type SoftwareChoice } from './installer';

  const details: Record<ServerSoftware, { icon: IconName; description: string }> = {
    vanilla: { icon: 'package', description: 'Run the original Minecraft server without mods.' },
    fabric: { icon: 'fabric', description: 'Use mods and modpacks made for Fabric.' },
    neoforge: { icon: 'anvil', description: 'Use mods and modpacks made for NeoForge.' },
  };
</script>

<script lang="ts">
  let {
    choices,
    onselect,
  }: {
    choices: SoftwareChoice[];
    onselect: (choice: SoftwareChoice) => void;
  } = $props();
  const prefix = $props.id();
</script>

<div class="software">
  {#each choices as choice (choice.id)}
    {@const detail = details[choice.id]}
    {@const id = prefix + choice.id}
    <button
      type="button"
      aria-label={softwareNames[choice.id]}
      aria-describedby={`${id}-description ${id}-versions`}
      onclick={() => onselect(choice)}
    >
      <span class="title">
        <span class="art"><Icon name={detail.icon} /></span>
        {softwareNames[choice.id]}
        <Icon name="arrow-right" />
      </span>
      <span id={`${id}-description`} class="description">{detail.description}</span>
      <span id={`${id}-versions`} class="releases">
        <span class="muted">Minecraft versions</span>
        <span>{choice.releases.map((release) => release.branch_id).join(' · ')}</span>
      </span>
    </button>
  {/each}
</div>

<style>
  .software {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(min(100%, 15rem), 1fr));
    gap: 1px;
    background: var(--mod-border);
    border: 1px solid var(--mod-border);
  }
  button {
    display: grid;
    grid-template-rows: auto 1fr auto;
    grid-template-columns: minmax(0, 1fr);
    gap: var(--wizard-padding);
    padding: var(--wizard-padding);
    border: 0;
    background: var(--mod-card);
    white-space: normal;
    line-height: var(--wizard-line-height);
    text-align: start;
  }
  button:focus-visible {
    outline-offset: -2px;
  }
  .title {
    display: grid;
    grid-template-columns: auto 1fr auto;
    align-items: center;
    gap: var(--wizard-padding);
    font-size: 1rem;
  }
  .art {
    display: grid;
    place-items: center;
    width: var(--control-height);
    height: var(--control-height);
    background: var(--mod-accent-wash);
    color: var(--mod-accent-text);
  }
  .art :global(svg) {
    width: 24px;
    height: 24px;
  }
  .description {
    align-self: start;
    font-size: 0.875rem;
    font-weight: 400;
  }
  .releases {
    display: grid;
    gap: var(--wizard-unit);
    padding-top: var(--wizard-gap);
    border-top: 1px solid var(--mod-border);
    font-weight: 500;
  }
</style>
