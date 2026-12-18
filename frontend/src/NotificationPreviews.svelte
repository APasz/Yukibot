<script lang="ts">
  import { onMount } from 'svelte';
  import AppShell from './lib/AppShell.svelte';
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
  let message = $state('Your changes have been saved.');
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

  $effect(() => center.configure({ position, density }));
  $effect(() => {
    if (!actionEnabled) return;
    return center.registerAction('preview.retry', async ({ id }) => {
      await new Promise<void>((resolve) => setTimeout(resolve, 350));
      actionCount += 1;
      center.update(id, { message: 'The sample action completed.' });
    });
  });
  onMount(() =>
    center.registerAction('preview.cancel', ({ id }) =>
      center.update(id, {
        phase: 'cancelled',
        message: 'The sample operation was cancelled.',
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
              {
                kind: 'command',
                id: 'preview.retry',
                label: 'Run sample action',
                dismiss_on_success: false,
              },
              {
                kind: 'link',
                id: 'preview.docs',
                label: 'Preview hub',
                url: '/mod-web/dev/previews',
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
  function startOperation(): void {
    progress = 0;
    operation = center.operation({
      message: 'Preparing the sample operation…',
      title: 'Sample operation',
      context: { node: 'Sample node', app: 'Sample app' },
      progress: indeterminate
        ? { kind: 'indeterminate' }
        : { kind: 'determinate', value: progress },
      actions: [
        {
          kind: 'command',
          id: 'preview.cancel',
          label: 'Cancel sample',
          dismiss_on_success: false,
        },
      ],
    });
  }
  function advanceOperation(): void {
    progress = Math.min(1, progress + 0.25);
    operation?.update({
      progress: { kind: 'determinate', value: progress },
      message: `Processing sample data: ${Math.round(progress * 100)}%`,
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
        message: 'A validated sample event reached the notification center.',
      },
    });
  }
  function finishOperation(phase: 'succeeded' | 'failed'): void {
    operation?.update({
      phase,
      message:
        phase === 'succeeded' ? 'The sample operation completed.' : 'The sample operation failed.',
      progress: null,
      actions: [],
    });
  }
</script>

<svelte:head><title>Notification Previews · Yukibot</title></svelte:head>
<AppShell identity={null} notificationCenter={center}>
  <header class="page-hero">
    <h1>Notification Previews</h1>
    <p class="hero-description">
      Exercise the Svelte notification core with local sample data. No application events or jobs
      are connected.
    </p>
  </header>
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
  <div class="actions">
    <a class="text-button" href="/mod-web/dev/previews">Back to Dev Previews</a>
    <a class="text-button" href="/mod-web/dev/toasts">Legacy NiceGUI toast controls</a>
  </div>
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
            message: 'This notification was created inside a dialog.',
            actions: [
              {
                kind: 'command',
                id: 'preview.retry',
                label: 'Run sample action',
                dismiss_on_success: false,
              },
            ],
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
  .text-button {
    font-size: 0.8rem;
    text-decoration: underline;
  }
</style>
