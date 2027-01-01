<script lang="ts">
  import ErrorToast from '../../notifications/ErrorToast.svelte';
  import { untrack, type Snippet } from 'svelte';
  import { ApiError, errorMessage } from '../../api';
  import Icon from '../../Icon.svelte';
  import JavaPicker from '../../JavaPicker.svelte';
  import {
    installedValue,
    proposedJava,
    releaseValue,
    requiresConsent,
    requiresPassword,
    updateCommand,
    type Catalogue,
    type Review,
  } from './model';
  import type { UpdateSession } from './session.svelte';

  let {
    layout,
    review,
    data,
    blocked,
    session,
    onback,
    onrefresh,
  }: {
    layout: Snippet<[Snippet, Snippet]>;
    review: Review;
    data: Catalogue;
    blocked: boolean;
    session: UpdateSession;
    onback: () => void;
    onrefresh: () => void;
  } = $props();
  const info = $derived(data.info);
  const verify = $derived(review.action === 'verify');
  const branch = $derived(review.target.branch);
  const steam = $derived(info.provider_kind === 'steamcmd');
  const downgrade = $derived(requiresConsent(review.target));
  const required = $derived(requiresPassword(review.target));
  const minecraft = $derived(info.minecraft);
  // A rejected request refreshes the catalogue. Keep this review's choice until the user leaves.
  let java = $state(untrack(() => proposedJava(minecraft)));
  const changes = $derived.by(() => {
    const version = [
      steam ? 'Build' : minecraft ? 'Loader' : 'Version',
      installedValue(info) ?? 'Unknown',
      releaseValue(branch) ?? 'Unknown',
    ];
    if (minecraft && java) return [version, ['Java', minecraft.java_major ?? 'Unknown', java]];
    if (minecraft || info.provider_kind === 'beammp') return [version];
    return [
      [steam ? 'Branch' : 'Channel', info.installed_branch_id ?? 'Unknown', review.target.id],
      version,
      ['Saved target', review.saved, verify ? review.saved : review.target.id],
    ];
  });
  let password = $state('');
  let consent = $state(false);
  let stale = $state(false);
  let error = $state('');
  $effect(() => {
    if (review.revision !== data.revision) {
      stale = true;
      password = '';
      consent = false;
    }
  });
  const disabled = $derived(blocked || stale || (downgrade && !consent) || (required && !password));

  async function start() {
    if (disabled) return;
    error = '';
    try {
      const command = updateCommand(review, consent, password, java);
      password = '';
      consent = false;
      await session.start(command);
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 412) stale = true;
      error = errorMessage(reason);
    }
  }
</script>

{@render layout(content, actions)}

{#snippet content()}
  <div class="panel-heading"><h3>Review {verify ? 'verification' : 'update'}</h3></div>
  {#if stale}
    <div class="message warning" role="alert">
      <Icon name="alert" />The installation or releases changed. Refresh and review the target
      again.
    </div>
  {:else}
    {#if error}<ErrorToast title="Game update" message={error} />{/if}
    {#if minecraft}
      {#if minecraft.default_heap}
        <div class="message warning">
          <Icon name="alert" />{info.provider_label} · The original heap limit is unknown. The new limit
          is {minecraft.max_heap_gib} GiB.
        </div>
      {:else}
        <div class="message">{info.provider_label} · Maximum heap {minecraft.max_heap_gib} GiB</div>
      {/if}
      {#if minecraft.java_versions?.length}
        <div class="java">
          <JavaPicker
            versions={minecraft.java_versions}
            bind:value={java}
            disabled={session.submitting}
          />
        </div>
      {/if}
    {/if}
    <table>
      <thead><tr><th>Change</th><th>Current</th><th>After success</th></tr></thead>
      <tbody>
        {#each changes as [label, before, after]}
          <tr class:changed={before !== after}>
            <th scope="row">{label}</th><td><code>{before}</code></td><td><code>{after}</code></td>
          </tr>
        {/each}
      </tbody>
    </table>
    <div class="message">
      <Icon name="info" />
      <span
        >{#if minecraft}
          {verify
            ? 'Verify reinstalls the current loader build.'
            : 'Check that your mods support the selected loader build.'}
          The Minecraft version, worlds and mods stay the same.
          {#if java && java !== minecraft.java_major}
            Review server overrides and substitutes again after the Java change.
          {/if}
          {#if review.target.id !== info.installed_branch_id}
            After the update, republish the client pack to enable downloads.
          {/if}
        {:else if info.provider_kind === 'beammp'}
          {verify
            ? 'Verify reinstalls the installed version.'
            : 'Update installs the selected version.'}
          Only the server executable changes. Configuration and resources stay in place.
        {:else if verify}
          {steam
            ? 'SteamCMD validates and repairs the installed branch. This can change the build.'
            : 'Factorio reinstalls the latest headless release on the installed channel. This can change the version.'}
          The saved target stays the same.
        {:else}
          The target is saved only after the update succeeds. The server stays stopped.
        {/if}</span
      >
    </div>
    {#if steam && (!branch || branch.password_required || branch.password_saved || branch.build_id == null)}
      <label class="password"
        >Beta password · {required ? 'Required' : branch?.password_saved ? 'Saved' : 'Optional'}
        <input
          type="password"
          autocomplete="off"
          maxlength="256"
          {required}
          disabled={session.submitting}
          placeholder={branch?.password_saved ? 'Use saved password' : 'Beta password'}
          bind:value={password}
          data-dialog-draft={!!password}
        />
        <small class="muted"
          >{verify
            ? 'Verification won’t save a new password.'
            : 'The node saves the password after a successful update.'}</small
        >
      </label>
    {/if}
    {#if downgrade}
      <label class="message warning">
        <input type="checkbox" disabled={session.submitting} bind:checked={consent} />
        I accept that this may install an older {steam ? 'build' : 'version'}.
      </label>
    {/if}
  {/if}
{/snippet}

{#snippet actions()}
  <div class="save-bar-actions action-group">
    {#if stale}
      <button class="primary" onclick={onrefresh}><Icon name="refresh" />Refresh releases</button>
    {:else}
      <button onclick={onback} disabled={session.submitting}><Icon name="arrow-left" />Back</button>
      <button class="primary" {disabled} onclick={start}>
        <Icon name={verify ? 'shield-check' : 'download'} />
        {session.submitting ? 'Starting…' : verify ? 'Start verification' : 'Start update'}
      </button>
    {/if}
  </div>
{/snippet}

<style>
  table {
    width: 100%;
    table-layout: fixed;
    border-collapse: collapse;
    font-size: 0.75rem;
    text-align: left;
  }
  th,
  td {
    padding: 12px;
    border-bottom: 1px solid var(--mod-border);
    border-inline-end: 1px solid var(--mod-border);
  }
  th {
    color: var(--mod-muted);
  }
  th:first-child {
    width: 23%;
  }
  .changed td {
    background: var(--mod-negative-surface);
    color: var(--mod-negative-text);
  }
  .changed td + td {
    background: var(--mod-positive-surface);
    color: var(--mod-positive-text);
  }
  .warning {
    background: var(--mod-warning-surface);
  }
  label.warning {
    cursor: pointer;
  }
  .password,
  .java {
    padding: 12px;
    border-bottom: 1px solid var(--mod-border);
  }
  .save-bar-actions {
    width: 100%;
    border: 0;
  }
  .save-bar-actions button:not(.primary) {
    flex: 1;
    justify-content: flex-start;
  }
  .save-bar-actions .primary {
    margin-left: auto;
    flex: 0 1 auto;
  }
  @media (max-width: 420px) {
    th,
    td {
      padding: 10px 6px;
    }
  }
</style>
