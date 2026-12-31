<script lang="ts">
  import type { Snippet } from 'svelte';
  import LoaderBuildPicker from '../../LoaderBuildPicker.svelte';
  import Icon from '../../Icon.svelte';
  import ReleaseIndicator from '../../ReleaseIndicator.svelte';
  import SelectionLabel from '../../SelectionLabel.svelte';
  import { branchKind, orderedBranches } from '../../releases';
  import AttemptDetails from './AttemptDetails.svelte';
  import VersionPair from './VersionPair.svelte';
  import {
    customError,
    installedValue,
    listedTarget,
    matches,
    releaseValue,
    requiresConsent,
    savedTarget,
    timestamp,
    verifyTarget,
    type Catalogue,
    type Review,
    type Target,
  } from './model';

  let {
    layout,
    data,
    blocked,
    unavailable,
    onrefresh,
    onreview,
    choice,
    onselect,
  }: {
    layout: Snippet<[Snippet, Snippet]>;
    data: Catalogue;
    blocked: boolean;
    unavailable: boolean;
    choice?: Target;
    onselect: (target?: Target) => void;
    onrefresh: () => void;
    onreview: (review: Review) => void;
  } = $props();
  const info = $derived(data.info);
  const minecraft = $derived(info.minecraft);
  const branches = $derived(minecraft ? info.branches : orderedBranches(info.branches));
  const builds = $derived(
    minecraft && {
      loader: minecraft.loader,
      game_version: minecraft.game_version,
      stable: branches.filter((branch) => !branch.opt_in).map((branch) => branch.branch_id),
      prereleases: branches.filter((branch) => branch.opt_in).map((branch) => branch.branch_id),
    },
  );
  const word = $derived(
    { factorio: 'channel', beammp: 'version', minecraft: 'version', steamcmd: 'branch' }[
      info.provider_kind
    ],
  );
  const saved = $derived(savedTarget(info));
  const byVersion = $derived(info.provider_kind === 'beammp' || info.provider_kind === 'minecraft');
  const first = $derived(branches.find((branch) => !branch.opt_in));
  const target = $derived(choice ?? (byVersion ? first && listedTarget(first) : saved));
  const installed = $derived(installedValue(info));
  const verify = $derived(verifyTarget(info));
  const custom = $derived(target?.branch === null);
  const validation = $derived(target && custom ? customError(info, target.id) : undefined);
  const value = $derived(releaseValue(target?.branch));
  const name = $props.id();

  function selectBuild(version: string) {
    const selected = branches.find((branch) => branch.branch_id === version);
    onselect(selected && listedTarget(selected));
  }

  function review(action: Review['action'], selection?: Target) {
    if (blocked || !selection) return;
    onreview({
      action,
      target: selection,
      revision: data.revision,
      saved: info.selected_branch_id,
    });
  }
</script>

{@render layout(content, actions)}

{#snippet content()}
  <div class="panel-heading">
    <h3>
      {info.provider_label}{#if info.app_id}
        · {info.app_id}{/if}
    </h3>
    {#if data.checked_at_unix_ms}
      <small class="heading-meta muted">Checked {timestamp(data.checked_at_unix_ms)}</small>
    {/if}
    <div class="panel-actions action-group">
      <button disabled={unavailable} onclick={onrefresh}><Icon name="refresh" />Refresh</button>
    </div>
  </div>
  <VersionPair
    before={{
      value: installed,
      branch: byVersion ? undefined : (info.installed_branch_id ?? null),
    }}
    after={{ value, branch: byVersion ? undefined : target?.id || 'Choose a ' + word }}
  />
  {#if !verify}
    <div class="message warning">
      <Icon name="alert" />Installed {word} unknown or unavailable. Update to an available {word} before
      verifying.
    </div>
  {/if}
  {#if !builds && !saved && !target}
    <div class="message warning">
      <Icon name="alert" />The saved {word} isn’t listed. Choose a target to continue.
    </div>
  {/if}
  {#if builds}
    <LoaderBuildPicker catalog={builds} bind:value={() => target?.id ?? '', selectBuild} />
  {:else}
    <div role="radiogroup" aria-label="Release {word}">
      {#each branches as branch (branch.branch_id)}
        {@const id = branch.branch_id}
        {@const available = releaseValue(branch)}
        <label class="selection-row">
          <input
            type="radio"
            {name}
            value={id}
            checked={target?.branch?.branch_id === id}
            onchange={() => onselect(listedTarget(branch))}
          />
          <ReleaseIndicator kind={branchKind(branch)} compact />
          <SelectionLabel text={branch.label} />
          {#if !byVersion && !matches(id, branch.label)}<small class="branch-id">{id}</small>{/if}
          <span class="metadata">
            {#if branch.password_required}
              <span data-tooltip={branch.password_saved ? 'Saved password' : 'Password required'}
                ><Icon name="lock" /><span class="optional"
                  >{branch.password_saved ? 'Saved password' : 'Password'}</span
                ></span
              >
            {:else if branch.confirm_downgrade}
              <span class="warning" data-tooltip="Possible downgrade"
                ><Icon name="alert" /><span class="optional">Downgrade</span></span
              >
            {:else if available != null && available === installed && matches(id, info.installed_branch_id)}
              <span>Installed</span>
            {/if}
            {#if !byVersion}<code>{available ?? 'Unknown'}</code>{/if}
          </span>
        </label>
      {/each}
      {#if info.allows_custom_branch}
        <label class="selection-row">
          <input
            type="radio"
            {name}
            checked={custom}
            onchange={() => onselect({ id: saved?.branch === null ? saved.id : '', branch: null })}
          />
          <ReleaseIndicator kind="named" compact />
          <SelectionLabel text="Custom branch" />
          <span class="metadata"><Icon name={custom ? 'chevron-down' : 'right'} /></span>
        </label>
        {#if custom && target}
          <label class="custom"
            >Custom Steam branch
            <input
              autocomplete="off"
              spellcheck="false"
              maxlength="128"
              placeholder="Branch name"
              value={target.id}
              oninput={(event) => onselect({ id: event.currentTarget.value, branch: null })}
            />
            <small class="muted" role="status"
              >{validation ??
                'The build is unknown. Confirm the possible downgrade in review.'}</small
            >
          </label>
        {/if}
      {/if}
    </div>
  {/if}
  {#if data.attempt}
    <div class="last"><AttemptDetails {data} attempt={data.attempt} history /></div>
  {/if}
{/snippet}

{#snippet actions()}
  <div class="save-bar-status" role="status">
    {#if !target || validation}<span class="muted">Choose a {word}</span>
    {:else if requiresConsent(target)}<Icon name="alert" /><span class="warning"
        >Possible downgrade</span
      >
    {:else if info.recovery_required}<span class="warning">Recovery required</span>
    {:else if byVersion && installed && value !== installed}<Icon name="download" />Update available
    {:else if !matches(target.id, info.installed_branch_id)}<Icon
        name="branch"
      />{info.installed_branch_id ? 'Switch' : 'Install'}
      {word}
    {:else if value == null}Build unknown
    {:else if byVersion && !matches(target.id, branches[0]?.branch_id)}Already installed
    {:else if value === installed}<Icon name="check" /><span class="positive">Up to date</span>
    {:else}<Icon name="download" />Update available{/if}
  </div>
  <div class="save-bar-actions action-group">
    <button disabled={blocked || !verify} onclick={() => review('verify', verify)}
      ><Icon name="shield-check" />
      {verify && !matches(verify.id, target?.id) ? 'Verify installed' : 'Verify / repair'}</button
    >
    <button
      class="primary"
      disabled={blocked || !target || !!validation}
      onclick={() => review('update', target)}>Review update <Icon name="arrow-right" /></button
    >
  </div>
{/snippet}

<style>
  .heading-meta {
    font-size: 0.75rem;
  }
  .selection-row {
    min-height: 48px;
    border-bottom: 1px solid var(--mod-border);
    font-size: 0.8rem;
  }
  .selection-row :global(.selection-check) {
    order: -1;
    margin-inline-start: 0;
  }
  .metadata,
  .metadata > span {
    display: flex;
    align-items: center;
    gap: 6px;
  }
  .metadata,
  .branch-id {
    color: var(--mod-muted);
    font-size: 0.72rem;
    font-weight: 500;
  }
  .metadata {
    margin-left: auto;
    flex-shrink: 0;
    gap: 10px;
  }
  .metadata :global(.icon) {
    width: 14px;
    height: 14px;
  }
  .custom {
    padding: 12px;
    background: var(--mod-card-2);
  }
  .last {
    margin-top: auto;
  }
  .save-bar-status {
    color: var(--mod-accent-text);
  }
  @media (max-width: 520px) {
    .optional,
    .heading-meta {
      display: none;
    }
    .selection-row {
      display: grid;
      grid-template-columns: auto auto minmax(0, 1fr) auto;
      column-gap: 7px;
      row-gap: 0;
      align-content: center;
    }
    .selection-row :global(.selection-check),
    .selection-row :global(.release-indicator),
    .metadata {
      grid-row: 1 / span 2;
    }
    .selection-row :global(.selection-text) {
      grid-column: 3;
    }
    .selection-row:not(:has(.branch-id)) :global(.selection-text) {
      grid-row: 1 / span 2;
    }
    .metadata {
      grid-column: 4;
    }
    .metadata {
      display: grid;
      justify-items: end;
      gap: 2px;
    }
    .branch-id {
      grid-column: 3;
    }
  }
</style>
