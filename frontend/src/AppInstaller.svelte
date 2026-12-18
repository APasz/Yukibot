<script lang="ts">
  import { onMount, tick, untrack } from 'svelte';
  import { redirectToSignIn } from './lib/signin';
  import AppShell from './lib/AppShell.svelte';
  import AppIcon from './lib/AppIcon.svelte';
  import Icon, { type IconName } from './lib/Icon.svelte';
  import { api, ApiError, errorMessage, requireData, sessionExpired } from './lib/api';
  import { notificationsFor, retryNotices } from './lib/notifications';
  import {
    changeInstallProfile,
    changeFactorioAccess,
    changeFactorioCredential,
    changeFactorioAuthenticationSource,
    selectFactorioCredentialSource,
    clearInstallSecrets,
    installDraft,
    installBranches,
    installFields,
    installInputValue,
    installerSteps,
    installRequest,
    refreshInstallDraft,
    releaseLabel,
    releaseKind,
    selectedProfile,
    stepLabels,
    validateRequirements,
    type InstallAvailability,
    type FactorioCredentialNode,
    type InstallCatalog,
    type InstallDraft,
    type InstallerConfiguration,
    type InstallerStep,
    type InstallJob,
    type InstallRecipe,
    type ReleaseKind,
  } from './lib/installer';
  import type { InstallerPreview } from './lib/notice-previews';

  let { preview: initialPreview }: { preview?: InstallerPreview } = $props();
  const preview = untrack(() => initialPreview);
  let configuration = $state.raw<InstallerConfiguration | null>(preview?.configuration ?? null);
  let availability = $state.raw<InstallAvailability | null>(
    preview?.availability ?? preview?.configuration.availability ?? null,
  );
  let catalog = $state.raw<InstallCatalog | null>(null);
  let recipe = $state.raw<InstallRecipe | null>(preview?.recipe ?? null);
  let draft = $state<InstallDraft | null>(preview?.recipe ? installDraft(preview.recipe) : null);
  let step = $state<InstallerStep>(preview?.step ?? 'node');
  let nodeName = $state(preview?.configuration.nodes[0]?.node_name ?? '');
  let jobId = $state(preview?.job?.status.job_id ?? '');
  let job = $state.raw<InstallJob | null>(preview?.job ?? null);
  let pending = $state<'config' | 'catalog' | 'release' | 'preflight' | 'start' | 'cancel' | null>(
    preview ? null : 'config',
  );
  let notice = $state<string | null>(preview?.error ?? null);
  let releaseError = $state<string | null>(preview?.releaseError ?? null);
  let statusError = $state<{ message: string; retryable: boolean } | null>(
    preview?.statusError ?? null,
  );
  let availabilityError = $state<string | null>(preview?.availabilityError ?? null);
  let preflightMessage = $state('');
  let credentialNodes = $state.raw<FactorioCredentialNode[]>([]);
  let credentialsLoading = $state(false);
  let credentialError = $state<string | null>(null);
  let accessError = $state<'expired' | 'forbidden' | null>(preview?.accessError ?? null);
  let advanced = $state(false);
  let installLogOpen = $state(false);
  let installLogElement = $state<HTMLTextAreaElement>();
  let heading = $state<HTMLHeadingElement>();
  let noticeElement = $state<HTMLDivElement>();
  let generation = 0;
  let jobGeneration = 0;
  let destroyed = false;
  let pollRunning = false;
  let pollFailures = 0;
  let pollTimer: ReturnType<typeof setTimeout> | undefined;
  let choiceRequests: AbortController | null = null;
  const STATUS_POLL_MS = 1500;
  const AVAILABILITY_POLL_MS = 5000;
  const MAX_POLL_DELAY_MS = 30000;
  const REQUEST_TIMEOUT_MS = 60000;
  const requests = new AbortController();
  const locked = $derived(pending === 'preflight' || pending === 'start' || !!job?.running);
  const notifications = $derived(notificationsFor(configuration?.identity.user_id ?? null));
  const feedback = retryNotices(() => notifications, 'installer');
  const steps = $derived(installerSteps(recipe));
  const node = $derived(configuration?.nodes.find((node) => node.node_name === nodeName));
  const profile = $derived(recipe && draft ? selectedProfile(recipe, draft) : null);
  const installLog = $derived(job?.status.log_lines.join('\n') ?? '');
  const installFailed = $derived(
    job?.status.state === 'failed' || job?.status.state === 'interrupted',
  );
  const credentialGroups = $derived(
    credentialNodes.map((node) => ({
      node,
      choices: node.sources.map((source) => ({
        key: JSON.stringify([node.node_name, source.app_name]),
        node,
        source,
      })),
    })),
  );
  const credentialChoices = $derived(credentialGroups.flatMap((group) => group.choices));
  const selectedCredential = $derived(
    credentialChoices.find(
      ({ node, source }) =>
        node.node_name === draft?.factorioCredentialSource?.node_name &&
        source.app_name === draft?.factorioCredentialSource?.app_name,
    ),
  );

  const branches = $derived(recipe ? installBranches(recipe) : []);
  const branchKind = $derived(recipe && draft ? releaseKind(recipe, draft) : null);
  const releaseIndicators: Record<ReleaseKind, { icon: IconName; description: string }> = {
    stable: {
      icon: 'shield-check',
      description: 'Stable branch: follows the current stable release.',
    },
    experimental: {
      icon: 'alert',
      description: 'Experimental branch: follows experimental or beta releases.',
    },
    pinned: { icon: 'pin', description: 'Pinned to a specific version branch.' },
    named: { icon: 'branch', description: 'Uses the selected release branch.' },
  };
  const releaseIndicator = $derived(branchKind ? releaseIndicators[branchKind] : null);
  const releaseHintId = $props.id();
  type WizardStatus = {
    tone: 'busy' | 'ready' | 'warning' | 'error';
    label: string;
    detail?: string;
  };
  const statusIcons: Record<WizardStatus['tone'], IconName> = {
    busy: 'spinner',
    ready: 'check',
    warning: 'alert',
    error: 'close',
  };
  const headerStatus = $derived.by((): WizardStatus | null => {
    if (pending === 'release') return { tone: 'busy', label: 'Loading branches' };
    if (pending === 'preflight') return { tone: 'busy', label: 'Checking setup' };
    if (pending === 'start') return { tone: 'busy', label: 'Starting install' };
    if (notice) return { tone: 'error', label: 'Check setup', detail: notice };
    if (step === 'release')
      return releaseError
        ? { tone: 'warning', label: 'Cached branches', detail: releaseError }
        : { tone: 'ready', label: 'Branches loaded' };
    if (step === 'review') {
      if (availabilityError)
        return { tone: 'error', label: 'Availability unknown', detail: availabilityError };
      if (availability?.blocked) return { tone: 'warning', label: 'Installer busy' };
      return { tone: 'ready', label: 'Ready to install', detail: preflightMessage };
    }
    return null;
  });

  $effect(() => {
    step;
    void tick().then(() => heading?.focus());
  });

  $effect(() => {
    if (installFailed) installLogOpen = true;
  });

  $effect(() => {
    const element = installLogElement;
    if (installLog && installLogOpen && element) {
      void tick().then(() => {
        element.scrollTop = element.scrollHeight;
      });
    }
  });

  function installerData<T>(result: { data?: T; error?: unknown; response: Response }): T {
    const detail =
      result.error &&
      typeof result.error === 'object' &&
      'detail' in result.error &&
      typeof result.error.detail === 'string'
        ? result.error.detail
        : null;
    return requireData(result, {
      [result.response.status]:
        detail ?? `The server returned HTTP ${result.response.status}. Please try again.`,
    });
  }

  function fail(
    error: unknown,
    scope: 'installer' | 'selection' = 'installer',
    retry?: () => Promise<void>,
  ): void {
    if (destroyed) return;
    if (sessionExpired(error)) {
      accessError = 'expired';
      clearTimeout(pollTimer);
      requests.abort();
      choiceRequests?.abort();
      redirectToSignIn();
      return;
    }
    if (retry) {
      feedback.show(scope === 'installer' ? 'config' : 'choices', errorMessage(error), retry);
      return;
    }
    notice = errorMessage(error);
    if (error instanceof ApiError && error.status === 403 && scope === 'installer') {
      accessError = 'forbidden';
      clearTimeout(pollTimer);
    }
    void tick().then(() => noticeElement?.focus());
  }

  function failAccess(error: unknown): void {
    if (error instanceof ApiError && (error.status === 401 || error.status === 403)) fail(error);
  }

  function requestSignal(choice = false): AbortSignal {
    const signals = [requests.signal, AbortSignal.timeout(REQUEST_TIMEOUT_MS)];
    if (choice) {
      choiceRequests?.abort();
      choiceRequests = new AbortController();
      signals.push(choiceRequests.signal);
    }
    return AbortSignal.any(signals);
  }

  function goTo(next: InstallerStep): void {
    if (locked) return;
    generation++;
    choiceRequests?.abort();
    choiceRequests = null;
    if (next === 'node' || next === 'app') {
      feedback.clear('releases');
      feedback.clear('choices');
      feedback.clear('credentials');
      recipe = null;
      draft = null;
      releaseError = null;
      preflightMessage = '';
      advanced = false;
      if (next === 'node') {
        nodeName = '';
        catalog = null;
      }
    }
    pending = null;
    notice = null;
    step = next;
  }

  function setFactorioAuthentication(updated: InstallDraft): void {
    draft = updated;
    notice = null;
    credentialError = null;
    if (!updated.publicListing || updated.factorioAuthenticationSource !== 'existing')
      feedback.clear('credentials');
  }

  async function loadCredentialSources(): Promise<void> {
    if (credentialsLoading) return;
    credentialsLoading = true;
    credentialError = null;
    const requestId = generation;
    try {
      const result = installerData(
        await api.GET('/api/app-installer/factorio-credential-sources', {
          signal: requestSignal(true),
        }),
      );
      if (destroyed || generation !== requestId) return;
      credentialNodes = result;
      feedback.clear('credentials');
      if (draft?.factorioCredentialSource) {
        const reference = draft.factorioCredentialSource;
        const source = result
          .find((node) => node.node_name === reference.node_name)
          ?.sources.find((source) => source.app_name === reference.app_name);
        if (
          !source ||
          source.unavailable_reason ||
          !source.credential_kinds.includes(draft.factorioCredential)
        ) {
          draft = { ...draft, factorioCredentialSource: null };
          credentialError =
            'The selected authentication is no longer available. Choose another source.';
        }
      }
    } catch (error) {
      if (
        !destroyed &&
        generation === requestId &&
        draft?.publicListing &&
        draft.factorioAuthenticationSource === 'existing'
      ) {
        if (sessionExpired(error)) fail(error);
        else
          feedback.show('credentials', errorMessage(error), retryCredentialSources, {
            title: 'Authentication sources unavailable',
          });
      }
    } finally {
      credentialsLoading = false;
    }
  }

  async function retryCredentialSources(): Promise<void> {
    if (locked) return;
    if (step !== 'requirements') goTo('requirements');
    await loadCredentialSources();
  }

  async function chooseNode(name: string): Promise<void> {
    if (locked) return;
    if (step !== 'app' || nodeName !== name) goTo('app');
    else generation++;
    nodeName = name;
    catalog = null;
    recipe = null;
    draft = null;
    job = null;
    advanced = false;
    pending = 'catalog';
    const requestId = generation;
    try {
      const result = installerData(
        await api.GET('/api/app-installer/nodes/{node_name}/catalog', {
          params: { path: { node_name: name } },
          signal: requestSignal(true),
        }),
      );
      if (destroyed || generation !== requestId) return;
      catalog = result;
      feedback.clear('choices');
    } catch (error) {
      if (generation === requestId) fail(error, 'selection', () => chooseNode(name));
    } finally {
      if (generation === requestId) pending = null;
    }
  }

  async function chooseRecipe(choice: InstallRecipe): Promise<void> {
    if (locked) return;
    goTo('release');
    recipe = choice;
    draft = installDraft(choice);
    advanced = false;
    await refreshRecipe();
  }

  async function refreshRecipe(): Promise<void> {
    if (!recipe || !draft || locked || pending === 'release') return;
    if (step !== 'release') goTo('release');
    const scope = recipe.scope;
    const requestId = ++generation;
    pending = 'release';
    releaseError = null;
    try {
      const result = installerData(
        await api.GET('/api/app-installer/nodes/{node_name}/apps/{scope}', {
          params: { path: { node_name: nodeName, scope } },
          signal: requestSignal(true),
        }),
      );
      if (destroyed || generation !== requestId || !draft) return;
      draft = refreshInstallDraft(result, draft);
      recipe = result;
      feedback.clear('releases');
    } catch (error) {
      if (!destroyed && generation === requestId) {
        releaseError = errorMessage(error);
        failAccess(error);
        if (!accessError)
          feedback.show(
            'releases',
            `Could not refresh release options; using cached choices. ${releaseError}`,
            refreshRecipe,
            { tone: 'warning' },
          );
      }
    } finally {
      if (generation === requestId) pending = null;
    }
  }

  function nextFromRelease(): void {
    if (!recipe || !draft || pending === 'release') return;
    if (
      !profile?.steam_branch_id &&
      !recipe.branches.some((branch) => branch.branch_id === draft?.branch)
    ) {
      fail(new Error('Choose an available release.'));
      return;
    }
    goTo(recipe.fields.length ? 'requirements' : 'server');
  }

  function nextFromRequirements(): void {
    if (!recipe || !draft) return;
    try {
      validateRequirements(recipe, draft);
      goTo('server');
    } catch (error) {
      fail(error);
    }
  }

  function changeProfile(value: string): void {
    if (!recipe || !draft) return;
    const profile = recipe.profiles.find((profile) => profile.profile === value);
    if (!profile) throw new Error('The selected installation profile is unavailable.');
    draft = changeInstallProfile(recipe, draft, profile.profile);
  }

  async function review(): Promise<void> {
    if (!recipe || !draft || locked) return;
    notice = null;
    try {
      const payload = installRequest(recipe, draft, true);
      pending = 'preflight';
      const result = installerData(
        await api.POST('/api/app-installer/nodes/{node_name}/preflight', {
          params: { path: { node_name: nodeName } },
          body: payload,
          signal: requestSignal(),
        }),
      );
      if (destroyed) return;
      preflightMessage = result.message;
      step = 'review';
    } catch (error) {
      fail(error, 'selection');
    } finally {
      pending = null;
    }
  }

  function updateJobUrl(): void {
    const url = new URL(window.location.href);
    if (jobId) {
      url.searchParams.set('node', nodeName);
      url.searchParams.set('job', jobId);
    } else {
      url.searchParams.delete('node');
      url.searchParams.delete('job');
    }
    window.history.replaceState(null, '', url);
  }

  async function startInstall(): Promise<void> {
    if (!recipe || !draft || locked || availability?.blocked || availabilityError || !availability)
      return;
    notice = null;
    try {
      const payload = installRequest(recipe, draft);
      jobGeneration++;
      pending = 'start';
      const result = installerData(
        await api.POST('/api/app-installer/nodes/{node_name}/jobs', {
          params: { path: { node_name: nodeName } },
          body: payload,
          signal: requestSignal(),
        }),
      );
      if (destroyed) return;
      job = result;
      jobId = result.status.job_id;
      availabilityError = null;
      feedback.clear('availability');
      feedback.clear('releases');
      feedback.clear('credentials');
      draft = clearInstallSecrets(recipe, draft);
      statusError = null;
      updateJobUrl();
    } catch (error) {
      fail(error, 'selection');
    } finally {
      pending = null;
      void poll();
    }
  }

  async function cancelInstall(): Promise<void> {
    if (!job?.running || pending === 'cancel' || job.status.state === 'cancel_requested') return;
    jobGeneration++;
    pending = 'cancel';
    notice = null;
    try {
      job = installerData(
        await api.POST('/api/app-installer/nodes/{node_name}/jobs/{job_id}/cancel', {
          params: { path: { node_name: nodeName, job_id: jobId } },
          signal: requestSignal(),
        }),
      );
      statusError = null;
      feedback.clear('status');
    } catch (error) {
      fail(error);
    } finally {
      pending = null;
    }
  }

  function schedulePoll(): void {
    clearTimeout(pollTimer);
    if (
      destroyed ||
      accessError ||
      !configuration ||
      document.hidden ||
      (job && !job.running) ||
      (jobId && statusError && !statusError.retryable)
    )
      return;
    const interval = jobId ? STATUS_POLL_MS : AVAILABILITY_POLL_MS;
    pollTimer = setTimeout(
      () => void poll(),
      Math.min(interval * 2 ** Math.min(pollFailures, 5), MAX_POLL_DELAY_MS),
    );
  }

  async function poll(): Promise<void> {
    if (pollRunning || destroyed || accessError || !configuration || document.hidden) return;
    clearTimeout(pollTimer);
    pollRunning = true;
    let failed = false;
    try {
      if (jobId) {
        if ((job && !job.running) || pending === 'cancel') return;
        const requestGeneration = jobGeneration;
        try {
          const result = installerData(
            await api.GET('/api/app-installer/nodes/{node_name}/jobs/{job_id}', {
              params: { path: { node_name: nodeName, job_id: jobId } },
              signal: requestSignal(),
            }),
          );
          if (!destroyed && requestGeneration === jobGeneration) {
            job = result;
            statusError = null;
            feedback.clear('status');
          }
        } catch (error) {
          if (destroyed || requestGeneration !== jobGeneration) return;
          failed = true;
          statusError = {
            message: errorMessage(error),
            retryable: !(
              error instanceof ApiError && [400, 401, 403, 404, 422].includes(error.status)
            ),
          };
          if (error instanceof ApiError && error.status === 404) job = null;
          failAccess(error);
          if (!accessError)
            feedback.show(
              'status',
              `${statusError.message}${statusError.retryable ? ' Progress will reconnect automatically.' : ''}`,
              poll,
              { title: 'Install progress unavailable' },
            );
        }
      } else {
        const requestGeneration = jobGeneration;
        try {
          const result = installerData(
            await api.GET('/api/app-installer/availability', { signal: requestSignal() }),
          );
          if (!destroyed && requestGeneration === jobGeneration) {
            availability = result;
            availabilityError = null;
            feedback.clear('availability');
          }
        } catch (error) {
          if (destroyed || requestGeneration !== jobGeneration) return;
          failed = true;
          availabilityError = errorMessage(error);
          failAccess(error);
          if (!accessError)
            feedback.show(
              'availability',
              `Install availability could not be checked: ${availabilityError}`,
              poll,
            );
        }
      }
    } finally {
      pollRunning = false;
      pollFailures = failed ? pollFailures + 1 : 0;
      schedulePoll();
    }
  }

  function newInstall(): void {
    if (job?.running || pending) return;
    jobGeneration++;
    jobId = '';
    job = null;
    installLogOpen = false;
    recipe = null;
    draft = null;
    catalog = null;
    statusError = null;
    availability = null;
    availabilityError = null;
    pollFailures = 0;
    feedback.clear('status');
    feedback.clear('availability');
    goTo('node');
    updateJobUrl();
    void poll();
  }

  async function load(): Promise<void> {
    pending = 'config';
    notice = null;
    try {
      configuration = installerData(
        await api.GET('/api/app-installer/config', { signal: requestSignal() }),
      );
      feedback.clear('config');
      accessError = null;
      availability = configuration.availability;
      const query = new URLSearchParams(window.location.search);
      jobId = query.get('job') ?? '';
      nodeName = query.get('node') ?? '';
      if (jobId && !nodeName) {
        jobId = '';
        throw new Error('This install link is missing its node.');
      }
      if (jobId) void poll();
      else schedulePoll();
    } catch (error) {
      fail(error, 'installer', load);
    } finally {
      pending = null;
    }
  }

  onMount(() => {
    if (preview?.releaseError)
      feedback.show(
        'releases',
        `Could not refresh release options; using cached choices. ${preview.releaseError}`,
        refreshRecipe,
        { tone: 'warning' },
      );
    if (preview?.availabilityError)
      feedback.show(
        'availability',
        `Install availability could not be checked: ${preview.availabilityError}`,
        poll,
      );
    if (preview?.statusError)
      feedback.show('status', preview.statusError.message, poll, {
        title: 'Install progress unavailable',
      });
    if (!preview) void load();
    const visibilityChanged = (): void => {
      if (document.hidden) clearTimeout(pollTimer);
      else void poll();
    };
    if (!preview) document.addEventListener('visibilitychange', visibilityChanged);
    return () => {
      destroyed = true;
      generation++;
      clearTimeout(pollTimer);
      document.removeEventListener('visibilitychange', visibilityChanged);
      requests.abort();
      choiceRequests?.abort();
    };
  });
</script>

<svelte:head><title>App Installer · Yukibot</title></svelte:head>

{#snippet releaseBadge()}
  {#if releaseIndicator}
    <span
      class="release-indicator"
      class:experimental={branchKind === 'experimental'}
      role="img"
      aria-label={releaseIndicator.description}
      title={releaseIndicator.description}
    >
      <Icon name={releaseIndicator.icon} />
      <span class="sr-only" id={releaseHintId}>{releaseIndicator.description}</span>
    </span>
  {/if}
{/snippet}

<AppShell
  identity={configuration?.identity ?? null}
  currentPage="/mod-web/app-installer"
  notificationCenter={notifications}
>
  <div class="installer">
    <header class="page-intro">
      <h1>App Installer</h1>
      <p class="muted">Choose a node, game, release, and server setup.</p>
    </header>
    {#if notice}
      <div class="notice error" role="alert" tabindex="-1" bind:this={noticeElement}>
        {notice}
      </div>
    {/if}
    {#if pending === 'config'}<section class="panel" role="status">Loading installer…</section>
    {:else if configuration && jobId}
      <section class="panel panel-stack status-panel" aria-label="Install status">
        <div class="status-heading panel-heading">
          <h2 class="selected-app">
            {#if job}<AppIcon scope={job.status.scope} size="small" />{/if}Install status
          </h2>
          <span class="heading-meta muted"
            >{job?.status.state.replaceAll('_', ' ') ?? 'Connecting'}</span
          >
        </div>
        {#if statusError && !job && !accessError}<div class="actions action-group">
            <button onclick={newInstall}><Icon name="arrow-left" />Back to installer</button>
          </div>{/if}
        {#if job}
          <p role="status">{job.status.summary}</p>
          {#if job.status.progress_percent !== null && job.status.progress_percent !== undefined}<div
              class="progress-row"
            >
              <progress max="100" value={job.status.progress_percent} aria-label="Install progress"
              ></progress><span>{job.status.progress_percent.toFixed(1)}%</span>
            </div>{/if}
          {#if job.status.detail?.trim() && job.status.detail.trim() !== job.status.summary.trim()}<p
              class="muted"
            >
              {job.status.detail}
            </p>{/if}
          {#if job.status.log_lines.length}<details class="install-log" bind:open={installLogOpen}>
              <summary
                >Installer output <span class="muted">({job.status.log_lines.length} lines)</span
                ></summary
              >
              <textarea
                aria-label="Installer output"
                readonly
                rows="6"
                bind:this={installLogElement}
                value={installLog}
              ></textarea>
            </details>{/if}
          <div class="actions action-group">
            <a href={job.operation_url}>View operation</a>{#if job.app_url}<a href={job.app_url}
                >Open app</a
              >{/if}
          </div>
          {#if job.running}<button
              class="danger"
              disabled={pending === 'cancel' ||
                job.status.state === 'cancel_requested' ||
                accessError !== null}
              onclick={cancelInstall}
              ><Icon name="close" />{pending === 'cancel' || job.status.state === 'cancel_requested'
                ? 'Cancellation requested…'
                : 'Cancel install'}</button
            >
          {:else}<button onclick={newInstall}><Icon name="plus" />Install another app</button>{/if}
        {:else if !statusError}<p role="status">Connecting to install…</p>{/if}
      </section>
    {:else if configuration && !configuration.nodes.length}<section class="panel">
        No app nodes are available.
      </section>
    {:else if configuration && availability?.blocked}
      <section
        class="panel status-panel"
        role="status"
        aria-labelledby="installer-unavailable-heading"
      >
        <h2 id="installer-unavailable-heading">
          {availability.recovering ? 'Reconciling install state' : 'Another install is active'}
        </h2>
        <p class="muted">
          {availability.recovering
            ? 'Waiting for all nodes to be reachable before making the installer available.'
            : 'The installer will be available when the active install finishes.'}
        </p>
        {#if availability.operation_url}<div class="actions action-group">
            <a href={availability.operation_url}>View active install</a>
          </div>{/if}
      </section>
    {:else if configuration}
      <section class="panel panel-stack wizard" aria-busy={pending !== null}>
        <ol class="steps" aria-label="Installation steps">
          {#each steps as item, index}<li
              class:current={step === item}
              class:complete={index < steps.indexOf(step)}
              aria-current={step === item ? 'step' : undefined}
            >
              <span>{index + 1}</span>{stepLabels[item]}
            </li>{/each}
        </ol>
        <div class="wizard-header panel-heading">
          <div>
            <span class="eyebrow">Step {steps.indexOf(step) + 1} of {steps.length}</span>
            <h2 bind:this={heading} tabindex="-1">
              {step === 'node'
                ? 'Choose a node'
                : step === 'app'
                  ? 'Choose a game'
                  : step === 'server'
                    ? 'Set up the server'
                    : step === 'review'
                      ? 'Review install'
                      : stepLabels[step]}
            </h2>
            {#if recipe}<p class="muted selected-app">
                <AppIcon scope={recipe.scope} size="small" />{node?.label} · {recipe.label}
              </p>{/if}
          </div>
          <div class="wizard-status heading-meta" role="status" aria-atomic="true">
            {#if headerStatus}
              <span
                class="status-message"
                class:busy={headerStatus.tone === 'busy'}
                class:error={headerStatus.tone === 'error'}
                class:warning={headerStatus.tone === 'warning'}
                title={headerStatus.detail}
              >
                <span class:spinning={headerStatus.tone === 'busy'}
                  ><Icon name={statusIcons[headerStatus.tone]} /></span
                >
                {headerStatus.label}
              </span>
            {/if}
          </div>
        </div>
        {#if step === 'node'}
          <div class="choices">
            {#each configuration.nodes as available}<button
                class="choice secondary"
                aria-pressed={available.node_name === nodeName}
                onclick={() => chooseNode(available.node_name)}
                ><span class="node-choice"
                  >{#if available.avatar_uri}<img
                      src={available.avatar_uri}
                      alt=""
                      referrerpolicy="no-referrer"
                    />{/if}<strong style:color={available.color_hex ?? undefined}
                    >{available.label}</strong
                  ></span
                >{#if available.label.toLowerCase() !== available.node_name.toLowerCase()}<span
                    class="muted">{available.node_name}</span
                  >{/if}</button
              >{/each}
          </div>
        {:else if step === 'app'}
          {#if pending === 'catalog'}<p role="status">
              Loading app choices…
            </p>{:else if catalog?.recipes.length}<div class="choices">
              {#each catalog.recipes as available}<button
                  class="choice secondary"
                  onclick={() => chooseRecipe(available)}
                  ><span class="app-choice"
                    ><AppIcon scope={available.scope} /><strong>{available.label}</strong></span
                  ></button
                >{/each}
            </div>{:else if catalog}<p class="muted">This node has no installable apps.</p>{/if}
          <div class="actions action-group">
            <button class="secondary" onclick={() => goTo('node')}
              ><Icon name="arrow-left" />Back</button
            >
          </div>
        {:else if recipe && draft}
          {#if step === 'release'}
            <fieldset
              class="release-fields"
              class:two-columns={recipe.profiles.length > 1 && !profile?.steam_branch_id}
              disabled={pending === 'release' || locked}
            >
              {#if recipe.profiles.length > 1}<label
                  >Installation<select
                    value={draft.profile}
                    onchange={(event) => changeProfile(event.currentTarget.value)}
                    >{#each recipe.profiles as available}<option value={available.profile}
                        >{available.label}</option
                      >{/each}</select
                  ></label
                >{/if}
              {#if profile?.steam_branch_id}<div class="release-summary">
                  <p>{releaseLabel(recipe, draft)}</p>
                  {@render releaseBadge()}
                </div>
                <p class="muted">
                  Fresh installation. Game and overhaul updates are deferred for this profile.
                </p>
                <label
                  >Optional ZIP path on {node?.label}<input
                    bind:value={draft.archiveSource}
                  /></label
                >
                <p class="muted">
                  Leave blank to download the official release, or supply the absolute path to a
                  complete ZIP already on this node.
                </p>
              {:else}
                <div class="release-row">
                  <label
                    >Release branch
                    <select
                      bind:value={draft.branch}
                      aria-describedby={releaseIndicator ? releaseHintId : undefined}
                    >
                      {#each branches as branch}<option value={branch.branch_id}
                          >{branch.label}</option
                        >{/each}
                    </select>
                  </label>
                  {@render releaseBadge()}
                </div>
              {/if}
            </fieldset>
            <div class="actions action-group">
              <button class="secondary" onclick={() => goTo('app')}
                ><Icon name="arrow-left" />Back</button
              ><button disabled={pending === 'release'} onclick={nextFromRelease}
                >Next<Icon name="arrow-right" /></button
              >
            </div>
          {:else if step === 'requirements'}
            <p class="muted">
              These values configure the new server. Secret values are never shown again here.
            </p>
            {#if recipe.scope === 'factorio'}
              <div class="requirement">
                <label for={`${releaseHintId}-listing`}>Server listing</label>
                <select
                  id={`${releaseHintId}-listing`}
                  value={draft.publicListing ? 'public' : 'direct'}
                  onchange={(event) => {
                    if (draft)
                      setFactorioAuthentication(
                        changeFactorioAccess(draft, event.currentTarget.value === 'public'),
                      );
                  }}
                >
                  <option value="direct">Direct connect only</option>
                  <option value="public">Public listing</option>
                </select>
              </div>
              {#if draft.publicListing}
                <div class="requirement">
                  <label for={`${releaseHintId}-authentication-source`}>Authentication source</label
                  >
                  <select
                    id={`${releaseHintId}-authentication-source`}
                    value={draft.factorioAuthenticationSource}
                    onchange={(event) => {
                      if (!draft) return;
                      const source =
                        event.currentTarget.value === 'existing' ? 'existing' : 'manual';
                      setFactorioAuthentication(changeFactorioAuthenticationSource(draft, source));
                      if (source === 'existing') void loadCredentialSources();
                    }}
                  >
                    <option value="manual">Enter manually</option>
                    <option value="existing">Copy from existing instance</option>
                  </select>
                </div>
                {#if draft.factorioAuthenticationSource === 'existing'}
                  <div class="requirement">
                    <label for={`${releaseHintId}-credential-instance`}
                      >Existing Factorio instance</label
                    >
                    <select
                      id={`${releaseHintId}-credential-instance`}
                      value={selectedCredential?.key ?? ''}
                      disabled={credentialsLoading}
                      onchange={(event) => {
                        if (!draft) return;
                        const choice = credentialChoices.find(
                          (choice) => choice.key === event.currentTarget.value,
                        );
                        setFactorioAuthentication(
                          choice
                            ? selectFactorioCredentialSource(
                                draft,
                                choice.node.node_name,
                                choice.source,
                              )
                            : { ...draft, factorioCredentialSource: null },
                        );
                      }}
                    >
                      <option value=""
                        >{credentialsLoading ? 'Loading instances…' : 'Choose an instance'}</option
                      >
                      {#each credentialGroups as { node: sourceNode, choices }}
                        <optgroup label={sourceNode.label}>
                          {#if sourceNode.unavailable_reason}
                            <option disabled>{sourceNode.unavailable_reason}</option>
                          {:else if !sourceNode.sources.length}
                            <option disabled>No installed Factorio instances</option>
                          {:else}
                            {#each choices as choice}
                              <option
                                value={choice.key}
                                disabled={!!choice.source.unavailable_reason ||
                                  !choice.source.credential_kinds.length}
                              >
                                {choice.source.label}{choice.source.username
                                  ? ` · ${choice.source.username}`
                                  : ''}{choice.source.unavailable_reason
                                  ? ` — ${choice.source.unavailable_reason}`
                                  : ''}
                              </option>
                            {/each}
                          {/if}
                        </optgroup>
                      {/each}
                    </select>
                    {#if selectedCredential}<p class="muted">
                        Node: {selectedCredential.node.label} · Username: {selectedCredential.source
                          .username}
                      </p>{/if}
                    <p class="muted">
                      Saved secrets stay on the servers. This creates an independent copy.
                    </p>
                    {#if credentialError}<p role="alert">{credentialError}</p>{/if}
                    <button
                      class="secondary"
                      disabled={credentialsLoading}
                      onclick={() => void loadCredentialSources()}
                      ><Icon name="refresh" />Refresh instances</button
                    >
                  </div>
                {/if}
                {#if draft.factorioAuthenticationSource === 'manual' || selectedCredential}
                  <div class="requirement">
                    <label for={`${releaseHintId}-authentication`}>Authentication</label>
                    <select
                      id={`${releaseHintId}-authentication`}
                      value={draft.factorioCredential}
                      onchange={(event) => {
                        if (draft)
                          setFactorioAuthentication(
                            changeFactorioCredential(
                              draft,
                              event.currentTarget.value === 'factorio_password'
                                ? 'factorio_password'
                                : 'factorio_token',
                            ),
                          );
                      }}
                    >
                      <option
                        value="factorio_token"
                        disabled={draft.factorioAuthenticationSource === 'existing' &&
                          !selectedCredential?.source.credential_kinds.includes('factorio_token')}
                        >Token (recommended)</option
                      >
                      <option
                        value="factorio_password"
                        disabled={draft.factorioAuthenticationSource === 'existing' &&
                          !selectedCredential?.source.credential_kinds.includes(
                            'factorio_password',
                          )}>Account password</option
                      >
                    </select>
                  </div>
                {/if}
              {/if}
            {/if}
            {#each installFields(recipe, draft) as field}<div class="requirement">
                <label
                  >{field.label}<input
                    type={field.kind === 'password' ? 'password' : 'text'}
                    bind:value={draft.inputs[field.key]}
                    required={field.required ||
                      (recipe.scope === 'factorio' && draft.publicListing)}
                    autocomplete="off"
                  /></label
                >{#if field.help_text}<p class="muted">
                    {field.help_text}
                  </p>{/if}{#if field.game_server_login_token_app_id}<p class="muted">
                    Required Steam App ID: {field.game_server_login_token_app_id}
                  </p>{/if}{#if field.action_label && field.action_url}<a
                    href={field.action_url}
                    target="_blank"
                    rel="noopener noreferrer">{field.action_label}</a
                  >{/if}
              </div>{/each}
            <div class="actions action-group">
              <button class="secondary" onclick={() => goTo('release')}
                ><Icon name="arrow-left" />Back</button
              ><button
                disabled={credentialsLoading && draft.factorioAuthenticationSource === 'existing'}
                onclick={nextFromRequirements}>Next<Icon name="arrow-right" /></button
              >
            </div>
          {:else if step === 'server'}
            <form
              onsubmit={(event) => {
                event.preventDefault();
                void review();
              }}
            >
              <fieldset disabled={locked}>
                <div class="fields">
                  <label>Server name<input bind:value={draft.friendlyName} required /></label><label
                    >Game port<input bind:value={draft.port} inputmode="numeric" /></label
                  >
                </div>
                <p class="muted">
                  Some games reserve related network ports as part of their server setup.
                </p>
                {#if recipe.scope === 'factorio'}<p class="muted">
                    Installation checks a disposable world. Add your mods and adjust generation
                    settings afterwards; your real world is created when you first start the server.
                    You can also upload and select an existing save.
                  </p>{/if}
                <button
                  class="secondary"
                  type="button"
                  aria-expanded={advanced}
                  onclick={() => (advanced = !advanced)}
                  ><Icon name="settings" />{advanced ? 'Hide' : 'Show'} advanced settings</button
                >
                {#if advanced}
                  <p class="muted">
                    The instance ID and install folder are suggested from this app's existing
                    instances.
                  </p>
                  <div class="fields">
                    <label
                      >Instance ID<input
                        bind:value={draft.instanceKey}
                        oninput={() => {
                          if (draft) draft.identityCustomized = true;
                        }}
                        required
                      /></label
                    ><label
                      >Install folder<input
                        bind:value={draft.subfolder}
                        oninput={() => {
                          if (draft) draft.identityCustomized = true;
                        }}
                        required
                      /></label
                    >
                  </div>
                  {#if draft.identityCustomized}<button
                      class="secondary"
                      type="button"
                      onclick={() => {
                        if (draft && recipe) {
                          draft.instanceKey = recipe.default_instance_key;
                          draft.subfolder = recipe.default_subfolder;
                          draft.identityCustomized = false;
                        }
                      }}><Icon name="undo" />Reset suggested IDs</button
                    >{/if}{/if}
                <div class="actions action-group">
                  <button
                    class="secondary"
                    type="button"
                    onclick={() => goTo(recipe?.fields.length ? 'requirements' : 'release')}
                    ><Icon name="arrow-left" />Back</button
                  ><button type="submit"
                    ><Icon name="check" />{pending === 'preflight'
                      ? 'Checking server setup…'
                      : 'Review install'}</button
                  >
                </div>
              </fieldset>
            </form>
          {:else if step === 'review'}
            <p class="muted">
              Check these choices before the installer begins. The node rechecks folder and instance
              availability when it starts.
            </p>
            <dl>
              {#each [['Node', node?.label], ['Game', recipe.label], ['Installation', profile?.label], ['Release', releaseLabel(recipe, draft)], ['Server name', draft.friendlyName], ['Game port', draft.port || 'Use game default'], ...(recipe.scope === 'factorio' ? [['Listing', draft.publicListing ? 'Public' : 'Direct connect only']] : []), ['Instance ID', draft.instanceKey], ['Install folder', draft.subfolder], ...(profile?.steam_branch_id ? [['Archive', draft.archiveSource || 'Official download']] : [])] as [label, value]}<div
                >
                  <dt>{label}</dt>
                  <dd>{value}</dd>
                </div>{/each}
            </dl>
            {#if draft.publicListing && draft.factorioCredentialSource}
              <p class="muted">
                Authentication: {selectedCredential?.node.label ??
                  draft.factorioCredentialSource.node_name} / {selectedCredential?.source.label ??
                  draft.factorioCredentialSource.app_name} · {draft.factorioCredential ===
                'factorio_token'
                  ? 'Token'
                  : 'Account password'}
              </p>
            {/if}
            {#each installFields(recipe, draft) as field}<p class="muted">
                {field.label}: {installInputValue(field.key, draft.inputs[field.key])
                  ? 'ready'
                  : 'not supplied'}
              </p>{/each}
            <div class="actions action-group">
              <button class="secondary" disabled={locked} onclick={() => goTo('server')}
                ><Icon name="arrow-left" />Back</button
              ><button
                class="primary"
                disabled={locked ||
                  accessError !== null ||
                  !availability ||
                  availability.blocked ||
                  !!availabilityError}
                onclick={startInstall}
                ><Icon name="download" />{pending === 'start'
                  ? 'Starting install…'
                  : 'Install'}</button
              >
            </div>
          {/if}
        {/if}
      </section>
    {/if}
  </div>
</AppShell>

<style>
  .wizard-header {
    display: flex;
    flex-wrap: wrap;
    align-items: stretch;
    justify-content: space-between;
    gap: 0;
    margin-block-start: 0;
  }
  .wizard-status {
    margin-left: auto;
  }
  .status-message,
  .status-message > span,
  .release-indicator {
    display: inline-flex;
    align-items: center;
    justify-content: center;
  }
  .status-message {
    gap: 8px;
    color: var(--mod-positive-text);
    font-size: 0.8rem;
  }
  .status-message.busy {
    color: var(--mod-muted);
  }
  .status-message.error {
    color: var(--mod-negative-text);
  }
  .status-message.warning,
  .release-indicator.experimental {
    color: var(--mod-warning-text);
  }
  .spinning {
    animation: spin 1s linear infinite;
  }
  @keyframes spin {
    to {
      transform: rotate(360deg);
    }
  }
  @media (prefers-reduced-motion: reduce) {
    .spinning {
      animation: none;
    }
  }
  .release-row,
  .release-summary {
    display: flex;
    align-items: flex-end;
    gap: 12px;
  }
  .release-row > label,
  .release-summary > p {
    flex: 1;
    min-width: 0;
  }
  .release-indicator {
    flex-shrink: 0;
    width: 24px;
    height: var(--control-height);
    color: var(--mod-muted);
  }
  .release-summary {
    align-items: center;
  }
  .installer,
  .wizard,
  .status-panel,
  .page-intro,
  fieldset,
  form,
  .requirement {
    display: grid;
    gap: var(--layout-gap);
  }
  .installer {
    padding-block: 0 12px;
  }
  .page-intro {
    gap: 4px;
  }
  .page-intro h1 {
    font-size: clamp(1.5rem, 3vw, 2rem);
  }
  .release-fields.two-columns {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    align-items: end;
  }
  .install-log summary {
    cursor: pointer;
    font-size: 0.85rem;
  }
  .install-log textarea {
    margin-top: 8px;
  }

  .steps {
    display: flex;
    flex-wrap: wrap;
    padding: 0;
    margin: calc(-1 * var(--panel-padding)) calc(-1 * var(--panel-padding))
      calc(-1 * var(--layout-gap));
    gap: 0;
    list-style: none;
    color: var(--mod-muted);
    font-size: 0.8rem;
  }
  .steps li {
    display: flex;
    align-items: center;
    gap: 8px;
    flex: 1 1 auto;
    min-width: 0;
    padding: 10px 12px;
    border-inline-end: 1px solid var(--mod-border);
    border-bottom: 1px solid var(--mod-border);
  }
  .steps li > span {
    display: grid;
    place-items: center;
    width: 26px;
    height: 26px;
    color: var(--mod-muted);
  }
  .steps .current {
    color: var(--mod-accent-text);
    font-weight: 700;
    background: var(--mod-accent-wash);
    box-shadow: inset 0 2px var(--mod-accent);
  }
  .steps .complete > span {
    color: var(--mod-accent-text);
  }
  .choices {
    border: 1px solid var(--mod-border);
  }
  .choices > button {
    border: 0;
    box-shadow: inset -1px -1px var(--mod-border);
    background: transparent;
  }
  .choices,
  .fields {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 12px;
  }
  .choices {
    gap: 0;
  }
  .choice {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    text-align: left;
    padding: 12px;
    min-height: 60px;
  }
  .node-choice,
  .app-choice,
  .selected-app {
    display: flex;
    align-items: center;
    gap: 12px;
  }
  .app-choice {
    white-space: normal;
  }
  .selected-app {
    gap: 8px;
  }
  .node-choice img {
    width: 36px;
    height: 36px;
    object-fit: cover;
  }
  .choice[aria-pressed='true'] {
    background: var(--mod-accent-wash);
    box-shadow:
      inset 0 2px var(--mod-accent),
      inset -1px -1px var(--mod-border);
  }
  fieldset {
    border: 0;
    margin: 0;
    padding: 0;
    min-width: 0;
  }
  .actions a,
  .requirement a {
    color: var(--mod-accent-text);
    font-size: 0.85rem;
  }
  .requirement {
    gap: 6px;
  }
  .progress-row {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 16px;
  }
  progress {
    flex: 1;
    min-width: 0;
    accent-color: var(--mod-accent);
  }
  .progress-row > span {
    flex-shrink: 0;
    white-space: nowrap;
  }
  textarea {
    font-family: monospace;
  }
  dl {
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 10px 24px;
    margin: 0;
  }
  dl > div {
    display: grid;
    gap: 2px;
    min-width: 0;
  }
  dt {
    color: var(--mod-muted);
    font-size: 0.85rem;
  }
  dd {
    margin: 0;
    font-size: 0.85rem;
    font-weight: 600;
  }
  h2:focus {
    outline: none;
  }
  @media (max-width: 900px) {
    dl {
      grid-template-columns: repeat(2, minmax(0, 1fr));
    }
  }
  @media (max-width: 600px) {
    .choices,
    .fields,
    .release-fields.two-columns {
      grid-template-columns: 1fr;
    }
    dl > div {
      grid-template-columns: 1fr;
      gap: 2px;
    }
  }
</style>
