<script lang="ts">
  import type { Snippet } from 'svelte';
  import Dialog from './Dialog.svelte';
  import PowerButton from './PowerButton.svelte';
  import { api, errorMessage, sessionExpired, validatedData } from './api';
  import { truncateMessage } from './notifications';
  import { useNotificationCenter } from './notifications/runtime';
  import { redirectToSignIn } from './signin';
  import { workspacePath, validationMessages, type InstancePath } from './workspace/api';
  import type { Action, PowerRuntime } from './workspace/model';
  import { recoveryMessage } from './workspace/update/model';

  let {
    path,
    title,
    runtime,
    unavailable,
    updating,
    recovery = false,
    surface = 'workspace',
    children,
  }: {
    path: InstancePath;
    title: string;
    runtime: PowerRuntime;
    unavailable: boolean;
    updating: boolean;
    recovery?: boolean;
    surface?: 'home' | 'workspace';
    children?: Snippet;
  } = $props();

  const getCenter = useNotificationCenter();
  let confirmKill = $state(false);
  type PowerRequest = { action: Action; from: PowerRuntime['state'] };
  let submitting = $state.raw<PowerRequest>();
  let submittingKill = $state(false);
  let accepted = $state.raw<PowerRequest>();
  const pending = $derived(submitting?.action ?? accepted?.action);
  const killing = $derived(submittingKill || accepted?.action === 'kill');
  const liveState = $derived(runtime.state);
  const liveAction = $derived(
    runtime.start_stop?.disabled ? undefined : runtime.start_stop?.action,
  );
  const canKill = $derived(runtime.kill?.disabled === false);

  // Cover a fallback refresh without locking the button if a short-lived task leaves no event.
  const actionSyncMs = 3_000;
  $effect(() => {
    if (!accepted) return;
    const stillOffered = accepted.action === 'kill' ? canKill : liveAction === accepted.action;
    if (unavailable || liveState !== accepted.from || !stillOffered) {
      accepted = undefined;
      return;
    }
    const timer = setTimeout(() => (accepted = undefined), actionSyncMs);
    return () => clearTimeout(timer);
  });

  const powerBusy = 'Wait for the current action to finish.';
  const killWarning = 'Kill stops the server immediately. Players can lose unsaved progress.';
  const powerUnavailable = $derived(
    unavailable ? 'Node unavailable.' : killing ? powerBusy : undefined,
  );
  const powerTransition = $derived.by(() => {
    // The live snapshot can change before the action request has settled.
    if (pending && pending !== 'kill') return pending;
    if (liveState === 'starting') return 'start';
    if (liveState === 'stopping') return 'stop';
  });
  const powerBlock = $derived.by(() => {
    const control = runtime.start_stop;
    if (!control) return;
    if (powerUnavailable) return powerUnavailable;
    if (updating) return 'Wait for the game update to finish.';
    if (recovery && control.action === 'start') return recoveryMessage;
    if (powerTransition || liveAction) return;
    if (liveState === null) return 'App status unavailable.';
    if (liveState === 'disabled') return 'This app is disabled.';
    return recovery ? recoveryMessage : 'Check app requirements and node capacity.';
  });
  const killBlock = $derived(
    powerUnavailable ??
      (canKill
        ? undefined
        : liveState === null
          ? 'App status unavailable.'
          : 'No running process.'),
  );

  const availableAction = $derived(powerBlock || powerTransition ? undefined : liveAction);

  $effect(() => {
    if (confirmKill && killBlock) confirmKill = false;
  });

  export function isPending() {
    return !!pending || killing;
  }

  function stop() {
    void run('stop');
  }

  export function stopAction() {
    return availableAction === 'stop' ? stop : undefined;
  }

  async function run(action: Action) {
    const request = { action, from: liveState };
    if (action === 'kill') {
      if (killBlock) return;
      submittingKill = true;
    } else {
      if (action !== availableAction) return;
      submitting = request;
    }
    const notifications = getCenter();
    try {
      const result = validatedData(
        await api.POST(`${workspacePath}/actions`, { params: { path }, body: { action } }),
        validationMessages,
      );
      // Kill supersedes an in-flight request, even if that response arrives after the next launch.
      if (action === 'kill' || submitting === request) {
        submitting = undefined;
        accepted = request;
      }
      notifications.notify({ message: truncateMessage(result.message), tone: 'positive' });
    } catch (reason) {
      if (sessionExpired(reason)) return redirectToSignIn();
      notifications.notify({ message: truncateMessage(errorMessage(reason)), tone: 'negative' });
    } finally {
      if (action === 'kill') submittingKill = false;
      else if (submitting === request) submitting = undefined;
    }
  }
</script>

{#if runtime.start_stop}
  {@const control = runtime.start_stop}
  {@const action = powerTransition ?? control.action}
  {@const busy = !!powerTransition && powerBlock === undefined}
  {@const label =
    powerTransition === 'start'
      ? 'Starting…'
      : powerTransition === 'stop'
        ? 'Stopping…'
        : control.label}
  <!-- A press begun on Start must never land on Stop after a live update. -->
  {#key action}
    <PowerButton
      {action}
      {label}
      {busy}
      {runtime}
      {surface}
      {title}
      disabled={!availableAction}
      tooltip={busy ? powerBusy : powerBlock}
      onclick={() => {
        if (action) void run(action);
      }}
    />
  {/key}
{/if}
{@render children?.()}
{#if surface === 'workspace' && runtime.kill}
  <PowerButton
    {surface}
    {title}
    action={runtime.kill.action}
    label={killing ? 'Killing…' : runtime.kill.label}
    {runtime}
    busy={killing && !unavailable}
    disabled={killBlock !== undefined}
    tooltip={killBlock ?? killWarning}
    onclick={() => (confirmKill = true)}
  />
{/if}

{#if confirmKill && runtime.kill}
  <Dialog title="Kill {title}?" onclose={() => (confirmKill = false)}>
    <p>{killWarning}</p>
    {#snippet footerActions()}
      <button onclick={() => (confirmKill = false)}>Cancel</button>
      <button
        class="danger"
        onclick={() => {
          confirmKill = false;
          void run('kill');
        }}>Kill server</button
      >
    {/snippet}
  </Dialog>
{/if}
