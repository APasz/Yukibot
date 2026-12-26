<script lang="ts">
  import Icon from '../../Icon.svelte';
  import { actions, requirementText, type Change, type Plan } from './factorio';

  let {
    plan,
    uploaded,
    omitted,
    completed,
    disabled,
    ontoggle,
  }: {
    plan: Plan;
    uploaded: boolean;
    omitted: number;
    completed: boolean;
    disabled: boolean;
    ontoggle: (change: Change) => void;
  } = $props();
  const roots = $derived([plan.root, ...plan.additional_roots]);
</script>

{#snippet identity(mod: Change)}
  {#if mod.page_url}
    <a href={mod.page_url} target="_blank" rel="noopener noreferrer"
      >{mod.title}<Icon name="external" /></a
    >
  {:else}<strong>{mod.title}</strong>{/if}
{/snippet}

{#snippet change(dep: Change, dependency: boolean)}
  {@const skip = dep.action === 'skip'}
  <div class="dependency" class:skipped={skip}>
    <div class="identity">
      {@render identity(dep)}
      {#if !dependency}<small><code>{dep.file_name}</code></small>{/if}
      {#each dep.required_by as req}<small>{requirementText(dep.mod_id, req)}</small>{/each}
      {#if dep.reason && !skip && dep.reason !== plan.blocked}<small class="warn"
          >{dep.reason}</small
        >{/if}
    </div>
    <div
      class="effect"
      class:warn={skip || dep.action === 'downgrade' || dep.action === 'blocked'}
      class:muted={dep.action === 'keep'}
    >
      <b>{actions[dep.action]}</b>
      <small>
        {#if dep.installed_version && dep.target_version && dep.target_version !== dep.installed_version}
          {dep.installed_version} → {dep.target_version}
        {:else}
          {dep.target_version ?? dep.installed_version ?? (skip ? 'No change' : '—')}
        {/if}
      </small>
    </div>
    {#if dependency && !completed}
      <button
        class:restore={skip}
        {disabled}
        aria-label={(skip ? 'Include ' : 'Skip ') + dep.title}
        onclick={() => ontoggle(dep)}>{skip ? 'Include' : 'Skip'}</button
      >
    {/if}
  </div>
{/snippet}

{#if uploaded}
  <div class="summary"><b>Selected ZIP files</b><span>Factorio {plan.game_version}</span></div>
  {#each roots as root (root.mod_id)}
    {@render change(root, false)}
  {/each}
{:else}
  <div class="artifact">
    <Icon name="package" />
    <code>{plan.root.file_name ?? plan.root.mod_id}</code>
    <b class:warn={plan.root.action === 'downgrade'}>{actions[plan.root.action]}</b>
  </div>
  {#if plan.root.reason && plan.root.reason !== plan.blocked}
    <div class="reason">{plan.root.reason}</div>
  {/if}
  {#each plan.root.required_by as req}
    <div class="reason">{requirementText(plan.root.mod_id, req)}</div>
  {/each}
{/if}
<div class="summary">
  <b>Required dependencies</b>
  <span>{plan.dependencies.length - omitted} of {plan.dependencies.length} included</span>
</div>
{#each plan.dependencies as dep (dep.mod_id)}
  {@render change(dep, true)}
{/each}
{#if !completed}
  {#if plan.blocked}
    <div class="notice error" role="alert"><Icon name="alert" />{plan.blocked}</div>
  {/if}
  {#if uploaded && roots.some((item) => item.action === 'downgrade')}
    <div class="notice warning">
      <Icon name="alert" />The selected ZIP files will downgrade installed mods.
    </div>
  {:else if plan.root.action === 'downgrade'}
    <div class="notice warning">
      <Icon name="alert" />This will replace {plan.root.installed_version} with an older release.
    </div>
  {/if}
  {#if plan.warning}
    <div class="notice warning" role="alert">
      <Icon name="alert" />
      <div>
        {plan.warning}
        {#if omitted}Verify any substitute before continuing.{/if}
      </div>
    </div>
  {/if}
{/if}

<style>
  .artifact,
  .dependency,
  a {
    display: flex;
    align-items: center;
    gap: 8px;
  }
  .artifact,
  .dependency,
  .reason {
    border-bottom: 1px solid var(--mod-border);
  }
  .artifact,
  .reason {
    padding: 9px 12px;
  }
  .artifact,
  .reason,
  small {
    color: var(--mod-muted);
    font-size: 0.75rem;
  }
  .artifact b {
    margin-left: auto;
    color: var(--mod-accent-text);
  }
  .dependency {
    align-items: stretch;
    gap: 0;
  }
  .identity,
  .effect {
    display: flex;
    flex-direction: column;
    justify-content: center;
    gap: 3px;
    padding: 9px 12px;
    min-width: 0;
  }
  .identity {
    flex: 1;
  }
  a {
    font-weight: 700;
    align-self: flex-start;
  }
  a :global(svg) {
    width: 13px;
    height: 13px;
    color: var(--mod-muted);
  }
  .effect {
    align-items: end;
    text-align: right;
    max-width: 32%;
    color: var(--mod-accent-text);
    font-size: 0.75rem;
  }
  small {
    font-size: 0.72rem;
  }
  .effect small {
    color: var(--mod-text);
  }
  .skipped {
    background: color-mix(in srgb, var(--mod-warning) 4%, transparent);
  }
  .effect.muted,
  .skipped .identity,
  .skipped .effect small {
    color: var(--mod-muted);
  }
  .warn,
  .artifact b.warn {
    color: var(--mod-warning-text);
  }
  button {
    border: 0;
    border-left: 1px solid var(--mod-border);
    font-size: 0.75rem;
    background: transparent;
    width: 72px;
    flex: none;
    padding: 5px;
    outline-offset: -2px;
  }
  button.restore {
    color: var(--mod-accent-text);
  }
  @media (max-width: 510px) {
    .identity,
    .effect,
    .artifact {
      padding-inline: 8px;
    }
    .effect {
      padding-left: 0;
    }
    button {
      width: 58px;
      font-size: 0.72rem;
    }
    small {
      font-size: 0.7rem;
    }
  }
</style>
