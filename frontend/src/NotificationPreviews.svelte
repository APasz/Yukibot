<script lang="ts">
  import { onMount } from 'svelte';
  import AppShell from './lib/AppShell.svelte';
  import PreviewHeader from './lib/PreviewHeader.svelte';
  import { randomId } from './lib/id';
  import { transferNotice, type Transfer } from './lib/transfers';
  import { DEV_PREVIEWS_PATH } from './lib/pages';
  import Dialog from './lib/Dialog.svelte';
  import {
    NotificationCenter,
    type NotificationHandle,
    type OperationHandle,
  } from './lib/notifications/center';
  import {
    catalog,
    commonInput,
    textLimits,
    type MessageNotification,
    type MessagePatch,
    type NotificationAction,
    type Presentation,
    type Settings,
  } from './lib/notifications/contracts';
  import settingsSchema from './generated/notification-settings.schema.json';
  import { historyEntries } from './lib/notifications/history';

  const ownerId = 'developer-preview';
  const center = new NotificationCenter({
    ownerId,
    storage: {
      getItem: (key) => sessionStorage.getItem(key),
      setItem: (key, value) => sessionStorage.setItem(key, value),
    },
    storageKey: 'yukibot-notification-preview:v1',
  });
  const tones = Object.keys(catalog.policies).filter((tone) => tone !== 'ongoing');
  let tone = $state<MessageNotification['tone']>('info');
  let message = $state('Changes saved');
  let title = $state('');
  let details = $state('');
  let preset = $state('default');
  let position = $state<Settings['position']>(catalog.settings.position);
  let density = $state<Settings['density']>(catalog.settings.density);
  let withActions = $state(false);
  let actionEnabled = $state(true);
  let persistent = $state(false);
  let variant = $state<Presentation['variant']>(null);
  let color = $state<Presentation['color']>(null);
  let previewError = $state<string | null>(null);
  let modal = $state(false);
  let operation = $state<OperationHandle | null>(null);
  let lastMessage = $state<NotificationHandle<MessagePatch> | null>(null);
  let progress = $state(0);
  let indeterminate = $state(false);
  let actionCount = $state(0);
  let backendRevision = 0;
  const entries = $derived(historyEntries($center));
  const hasLastMessage = $derived(lastMessage !== null && entries.has(lastMessage.id));
  const operationData = $derived(operation ? entries.get(operation.id)?.notification : undefined);
  const operationRunning = $derived(
    operationData?.kind === 'operation' && operationData.phase === 'running',
  );

  const sampleAction: NotificationAction = {
    kind: 'command',
    id: 'preview.retry',
    label: 'Run action',
    dismiss_on_success: false,
  };

  $effect(() => center.configure({ position, density }));
  $effect(() => {
    if (!actionEnabled) return;
    return center.registerAction(sampleAction.id, async ({ id }) => {
      await new Promise<void>((resolve) => setTimeout(resolve, 350));
      actionCount += 1;
      center.update(id, { message: 'Action complete' });
    });
  });
  onMount(() =>
    center.registerAction('preview.cancel', ({ id }) =>
      center.update(id, {
        phase: 'cancelled',
        message: 'Cancelled',
        progress: null,
        actions: [],
      }),
    ),
  );

  function showMessage(group = false): void {
    previewError = null;
    try {
      lastMessage = center.notify({
        message,
        tone,
        title: title || null,
        details: details || null,
        preset,
        group_key: group ? 'preview-group' : null,
        presentation: {
          ...(persistent ? { timeout_ms: 0, dismissible: true } : {}),
          variant,
          color,
        },
        actions: withActions
          ? [
              sampleAction,
              {
                kind: 'link',
                id: 'preview.docs',
                label: 'Preview hub',
                url: DEV_PREVIEWS_PATH,
                new_tab: false,
              },
            ]
          : [],
      });
    } catch (error) {
      previewError =
        error instanceof Error ? error.message : 'The notification could not be created.';
    }
  }
  const samples = new Map<string, { timer: ReturnType<typeof setInterval>; sample: Transfer }>();
  const cancelTransfer = 'preview.transfer.cancel';
  onMount(() => {
    const unregister = center.registerAction(cancelTransfer, ({ id }) => {
      const active = samples.get(id);
      if (!active) throw new Error('Sample transfer is no longer running.');
      clearInterval(active.timer);
      samples.delete(id);
      center.operation(transferNotice({ ...active.sample, phase: 'cancelled' }));
    });
    return () => {
      unregister();
      for (const { timer } of samples.values()) clearInterval(timer);
    };
  });

  function simulate(direction: Transfer['direction']) {
    const upload = direction === 'upload';
    const size = 64 * 1024 ** 2;
    const sample: Transfer = {
      id: randomId(),
      label: upload ? 'sample-mod.zip' : 'sample-world.zip',
      node: 'Sample node',
      app: 'Sample app',
      direction,
      phase: 'preparing',
      progress: { kind: 'bytes', transferred: 0, total: indeterminate ? null : size },
      failure: null,
      retry_path: null,
    };
    const { id } = center.operation(transferNotice(sample, cancelTransfer));
    const timer = setInterval(() => {
      if (sample.progress.transferred < size) {
        sample.progress.transferred += size / 16;
        if (sample.phase === 'transferring') {
          if (center.hasNotification(id)) center.updateProgress(id, sample.progress);
          return;
        }
        sample.phase = 'transferring';
      } else if (upload && sample.phase !== 'processing') {
        sample.phase = 'processing';
      } else {
        sample.phase = upload ? 'ready' : 'succeeded';
        clearInterval(timer);
        samples.delete(id);
      }
      if (center.hasNotification(id)) center.operation(transferNotice(sample, cancelTransfer));
    }, 400);
    samples.set(id, { timer, sample });
  }

  function startOperation(): void {
    progress = 0;
    operation = center.operation({
      message: 'Preparing',
      title: 'Sample operation',
      context: { node: 'Sample node', app: 'Sample app' },
      progress: indeterminate
        ? { kind: 'indeterminate' }
        : { kind: 'determinate', value: progress },
      actions: [
        {
          kind: 'command',
          id: 'preview.cancel',
          label: 'Cancel',
          dismiss_on_success: false,
        },
      ],
    });
  }
  function advanceOperation(): void {
    progress = Math.min(1, progress + 0.25);
    operation?.update({
      progress: { kind: 'determinate', value: progress },
      message: 'Processing',
    });
  }
  function backendEvent(): void {
    backendRevision = Math.max(Date.now(), backendRevision + 1);
    center.acceptEvent({
      version: 1,
      kind: 'upsert',
      owner_id: ownerId,
      event_id: crypto.randomUUID(),
      id: 'preview-backend',
      revision: backendRevision,
      resurface: true,
      notification: {
        ...commonInput({ title: 'Backend contract' }),
        kind: 'message',
        tone: 'info',
        message: 'Event received',
      },
    });
  }
  function finishOperation(phase: 'succeeded' | 'failed'): void {
    operation?.update({
      phase,
      message: phase === 'succeeded' ? 'Completed' : 'Failed',
      progress: null,
      actions: [],
    });
  }
</script>

<AppShell identity={null} notificationCenter={center}>
  <PreviewHeader
    title="Notification Previews"
    description="Test toast messages, actions and progress with local sample data."
  />
  <section class="panel" aria-labelledby="message-title">
    <div class="panel-heading"><h2 id="message-title">Messages</h2></div>
    <div class="control-grid">
      <label
        >Tone<select bind:value={tone}
          >{#each tones as value}<option {value}>{value}</option>{/each}</select
        ></label
      >
      <label
        >Preset<select bind:value={preset}
          >{#each Object.keys(catalog.presets) as value}<option {value}>{value}</option
            >{/each}</select
        ></label
      >
      <label
        >Toast style<select bind:value={variant}>
          <option value={null}>Automatic</option>
          <option value="status">Status</option>
          <option value="console">Console</option>
        </select></label
      >
      <label
        >Colour<select bind:value={color}>
          <option value={null}>Automatic</option>
          <option value="accent">Configured accent</option>
          <option value="semantic">Semantic colours</option>
        </select></label
      >
      <label
        >Title<input
          bind:value={title}
          maxlength={textLimits.title}
          placeholder="Optional title"
        /></label
      >
      <label>Message<input bind:value={message} maxlength={textLimits.message} /></label>
      <label class="wide"
        >Details<textarea
          bind:value={details}
          maxlength={textLimits.details}
          placeholder="Optional expandable details"
        ></textarea></label
      >
    </div>
    <div class="actions">
      <label class="check-label"
        ><input type="checkbox" bind:checked={withActions} />Include actions</label
      >
      <label class="check-label"
        ><input type="checkbox" bind:checked={persistent} />Keep until dismissed</label
      >
    </div>
    <div class="actions action-group">
      <button class="primary" onclick={() => showMessage()} disabled={!message.trim()}
        >Show message</button
      >
      <button onclick={() => showMessage(true)} disabled={!message.trim()}>Grouped message</button>
      <button
        onclick={() => {
          for (let index = 1; index <= 6; index++)
            center.notify({ message: `Queued message ${index}` });
        }}>Queue six</button
      >
      <button
        onclick={() => lastMessage?.update({ message: 'The existing message was updated.' })}
        disabled={!hasLastMessage}>Update last message</button
      >
    </div>
    <p class="caption" aria-live="polite">Sample actions completed: {actionCount}</p>
    {#if previewError}<p class="notice error" role="alert">{previewError}</p>{/if}
    <label class="check-label"
      ><input type="checkbox" bind:checked={actionEnabled} />Enable sample action</label
    >
  </section>
  <section class="panel" aria-labelledby="operation-title">
    <div class="panel-heading"><h2 id="operation-title">Operations</h2></div>
    <p class="section-description">
      Progress and completion update one notification. Dismissing it does not cancel the sample
      operation.
    </p>
    <label class="check-label"
      ><input type="checkbox" bind:checked={indeterminate} />Indeterminate progress</label
    >
    <div class="actions action-group">
      <button onclick={() => simulate('upload')}>Simulate upload</button>
      <button onclick={() => simulate('download')}>Simulate download</button>
      <button onclick={startOperation}>Start operation</button>
      <button onclick={advanceOperation} disabled={!operationRunning || progress >= 1}
        >Advance progress</button
      >
      <button onclick={() => finishOperation('succeeded')} disabled={!operationRunning}
        >Succeed operation</button
      >
      <button onclick={() => finishOperation('failed')} disabled={!operationRunning}
        >Fail operation</button
      >
    </div>
  </section>
  <section class="panel" aria-labelledby="delivery-title">
    <div class="panel-heading"><h2 id="delivery-title">Delivery and history</h2></div>
    <div class="control-grid">
      <label
        >Placement<select bind:value={position}
          >{#each settingsSchema.$defs.NotificationPosition.enum as value}<option {value}
              >{value}</option
            >{/each}</select
        ></label
      >
      <label
        >Density<select bind:value={density}
          >{#each settingsSchema.properties.density.enum as value}<option {value}>{value}</option
            >{/each}</select
        ></label
      >
    </div>
    <div class="actions action-group">
      <button onclick={() => center.openHistory()}>Open history</button>
      <button onclick={() => center.dismissAll()}>Dismiss all</button>
      <button onclick={backendEvent}>Simulate backend event</button>
      <button
        onclick={() => {
          modal = true;
        }}>Open sample dialog</button
      >
    </div>
    <p class="caption">
      History survives reloads in this tab; archived notifications do not reappear as toasts.
    </p>
  </section>
</AppShell>
{#if modal}
  <Dialog
    title="Sample dialog"
    onclose={() => {
      modal = false;
    }}
  >
    <p class="muted">Notifications remain usable while a modal is open.</p>
    <div class="actions action-group">
      <button
        onclick={() =>
          center.notify({
            message: 'Dialog notification',
            actions: [sampleAction],
            presentation: { timeout_ms: 0, dismissible: true },
          })}>Notify from dialog</button
      >
    </div>
  </Dialog>
{/if}

<style>
  .control-grid {
    margin-top: 16px;
  }
  .wide {
    grid-column: 1 / -1;
  }
</style>
