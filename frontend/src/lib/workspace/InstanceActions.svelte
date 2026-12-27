<script lang="ts">
  import ErrorToast from '../notifications/ErrorToast.svelte';
  import { tick } from 'svelte';
  import { api, errorMessage, validatedData } from '../api';
  import Dialog from '../Dialog.svelte';
  import Icon from '../Icon.svelte';
  import ProfileMigration from './ProfileMigration.svelte';
  import { workspacePath, validationMessages, type InstancePath } from './api';
  import { type Command, type Properties } from './properties';

  let {
    config = $bindable(),
    path,
    disabled,
    onbusy,
  }: {
    config: Properties;
    path: InstancePath;
    disabled: boolean;
    onbusy: (busy: boolean) => void;
  } = $props();
  let commands = $state<HTMLDivElement>();
  let expanded = $state(false);

  async function toggleActions() {
    expanded = !expanded;
    token = '';
    if (expanded) {
      await tick();
      commands?.scrollIntoView({ block: 'nearest' });
    }
  }
  let confirming = $state<'delete' | 'clear_steam_game_server_login_token'>();
  let migration = $state(false);
  const running = $derived(config.running);
  const enabled = $derived(config.enabled);
  const configured = $derived(config.token?.configured);
  let token = $state('');
  let feedback = $state('');
  let error = $state('');

  async function run(command: Command) {
    if (disabled) return;
    onbusy(true);
    error = '';
    feedback = '';
    confirming = undefined;
    try {
      const result = validatedData(
        await api.POST(`${workspacePath}/actions`, { params: { path }, body: command }),
        validationMessages,
      );
      switch (command.action) {
        case 'delete':
          window.location.assign(config.node_url);
          return;
        case 'enable':
        case 'disable':
          config = { ...config, enabled: command.action === 'enable' };
          break;
        case 'set_steam_game_server_login_token':
        case 'clear_steam_game_server_login_token':
          if (config.token)
            config = {
              ...config,
              token: {
                ...config.token,
                configured: command.action === 'set_steam_game_server_login_token',
              },
            };
          token = '';
      }
      feedback = result.message;
    } catch (reason) {
      error = errorMessage(reason);
    } finally {
      onbusy(false);
    }
  }
</script>

<button type="button" class="expand" aria-expanded={expanded} onclick={toggleActions}>
  Instance actions <Icon name="chevron-down" />
</button>
{#if expanded}
  <div class="commands" bind:this={commands}>
    {#if config.token}
      {@const status = config.token}
      <div class="token">
        <div>
          <strong>Steam login token</strong> · App {status.game_app_id} · {configured
            ? 'Configured'
            : 'Unset'}
          <a href={status.management_url} target="_blank" rel="noreferrer">Manage tokens</a>
        </div>
        {#if status.can_edit}
          <div class="token-controls">
            <input
              type="password"
              autocomplete="off"
              aria-label="Steam login token"
              placeholder="New login token"
              bind:value={token}
              data-dialog-draft={!!token}
              {disabled}
              onkeydown={(e) => {
                if (e.key === 'Enter') e.preventDefault();
              }}
            />
            <div class="action-group">
              <button
                type="button"
                disabled={disabled || !token.trim()}
                onclick={() =>
                  run({ action: 'set_steam_game_server_login_token', token: token.trim() })}
                >Set token</button
              >
              <button
                type="button"
                class="danger"
                disabled={disabled || !configured}
                onclick={() => (confirming = 'clear_steam_game_server_login_token')}>Remove</button
              >
            </div>
          </div>
        {:else}
          <span>Root access required.</span>
        {/if}
      </div>
    {/if}
    <div class="action-group actions">
      <button
        type="button"
        {disabled}
        onclick={() => run({ action: enabled ? 'disable' : 'enable' })}
      >
        <Icon name="power" />{enabled ? 'Disable' : 'Enable'} instance
      </button>
      {#if config.can_migrate !== null}
        <button
          type="button"
          disabled={disabled || !config.can_migrate || running}
          onclick={() => (migration = true)}
        >
          <Icon name="players" />Migrate player profiles
        </button>
      {/if}
      {#if config.can_delete}
        <button type="button" class="danger" {disabled} onclick={() => (confirming = 'delete')}
          ><Icon name="disabled" />Delete instance</button
        >
      {/if}
    </div>
    {#if config.can_migrate === false}
      <p>Profile migration requires save and configuration write access.</p>
    {:else if config.can_migrate && running}
      <p>Stop the server before profile migration.</p>
    {/if}
    {#if error}<ErrorToast title="Instance actions" message={error} />{:else if feedback}<p
        role="status"
      >
        {feedback}
      </p>{/if}
  </div>
{/if}
{#if confirming}
  {@const action = confirming}
  {@const removing = action === 'delete'}
  <Dialog
    title={removing ? 'Delete ' + config.values.friendly_name + '?' : 'Remove Steam login token?'}
    onclose={() => (confirming = undefined)}
  >
    <p>
      {removing
        ? 'Permanently delete the managed install directory and instance configuration. Back up saves and mods first. External saves require separate cleanup.'
        : 'Remove the stored token. Anonymous Steam login takes effect on restart.'}
    </p>
    {#snippet footerActions()}
      <button type="button" onclick={() => (confirming = undefined)}>Cancel</button>
      <button type="button" class="danger" onclick={() => run({ action })}
        >{removing ? 'Delete instance' : 'Remove token'}</button
      >
    {/snippet}
  </Dialog>
{/if}
{#if migration}
  <ProfileMigration {path} stopped={!running} onclose={() => (migration = false)} />
{/if}

<style>
  .expand {
    width: 100%;
    min-height: 42px;
    background: transparent;
    border: 0;
    font-size: 0.8125rem;
  }
  .expand[aria-expanded='true'] :global(svg) {
    transform: rotate(180deg);
  }
  .commands,
  .token {
    display: grid;
    font-size: 0.8125rem;
    min-width: 0;
  }
  .token,
  .commands p {
    padding: 10px 12px;
    margin: 0;
    gap: 8px;
    border-top: 1px solid var(--mod-border);
  }
  .token a {
    color: var(--mod-accent-text);
    text-decoration: underline;
  }
  .token-controls {
    display: flex;
    flex-wrap: wrap;
  }
  .token-controls input {
    flex: 1 1 12rem;
  }
  .actions {
    border-width: 1px 0 0;
    flex-wrap: wrap;
  }
  .actions button {
    flex: 1 1 auto;
    font-size: 0.8125rem;
  }
  .commands p {
    color: var(--mod-muted);
  }
  @container (max-width:540px) {
    .actions button {
      flex-basis: 100%;
      border-width: 0 0 1px;
    }
    .token-controls .action-group {
      width: 100%;
    }
    .token-controls button {
      flex: 1;
    }
  }
</style>
