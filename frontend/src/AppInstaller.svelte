<script lang="ts">
  import { onMount, tick, untrack } from 'svelte';
  import AppIcon from './lib/AppIcon.svelte';
  import AppShell from './lib/AppShell.svelte';
  import Icon, { type IconName } from './lib/Icon.svelte';
  import { api, ApiError, errorMessage, requireData, sessionExpired } from './lib/api';
  import {
    changeFactorioAccess,
    changeFactorioAuthenticationSource,
    changeFactorioCredential,
    changeInstallProfile,
    clearInstallSecrets,
    installBranches,
    installDraft,
    installerSteps,
    installFields,
    installRequest,
    refreshInstallDraft,
    releaseKind,
    releaseLabel,
    selectedProfile,
    selectFactorioCredentialSource,
    stepLabels,
    validateRequirements,
    type FactorioCredentialNode,
    type InstallAvailability,
    type InstallCatalog,
    type InstallDraft,
    type InstallerConfiguration,
    type InstallerStep,
    type InstallJob,
    type InstallRecipe,
    type ReleaseKind,
  } from './lib/installer';
  import type { InstallerPreview } from './lib/notice-previews';
  import { notificationsFor, retryNotices } from './lib/notifications';
  import { redirectToSignIn } from './lib/signin';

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
  let visibleInputs = $state<Partial<Record<keyof InstallDraft['inputs'], boolean>>>({});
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
  const previousStep = $derived<InstallerStep | null>(steps[steps.indexOf(step) - 1] ?? null);
  const fieldStep = $derived(step !== 'node' && step !== 'app');
  const node = $derived(configuration?.nodes.find((node) => node.node_name === nodeName));
  const profile = $derived(recipe && draft ? selectedProfile(recipe, draft) : null);
  const installLog = $derived(job?.status.log_lines.join('\n') ?? '');
  const installFailed = $derived(
    job?.status.state === 'failed' || job?.status.state === 'interrupted',
  );
  const credentialGroups = $derived(
    credentialNodes
      .filter((node) => node.sources.length > 0)
      .map((node) => ({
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
  type ReviewItem = { label: string; value: string };
  const reviewItems = $derived.by((): ReviewItem[] => {
    if (step !== 'review' || !recipe || !draft || !profile) return [];
    const payload = installRequest(recipe, draft, true);
    const items: ReviewItem[] = [
      { label: 'Node', value: node?.label ?? nodeName },
      { label: 'Game', value: recipe.label },
      { label: 'Installation', value: profile.label },
      { label: 'Release', value: releaseLabel(recipe, draft) },
      { label: 'Server name', value: payload.friendly_name },
      {
        label: 'Game port',
        value: payload.port === null ? 'Use game default' : String(payload.port),
      },
    ];
    if (recipe.scope === 'factorio')
      items.push({
        label: 'Listing',
        value: draft.publicListing ? 'Public' : 'Direct connect only',
      });
    items.push(
      { label: 'Instance ID', value: payload.instance_key },
      { label: 'Install folder', value: payload.subfolder },
    );
    if (profile.steam_branch_id)
      items.push({ label: 'Archive', value: payload.archive_source || 'Official download' });
    if (draft.publicListing && draft.factorioCredentialSource)
      items.push({
        label: 'Authentication',
        value: `${selectedCredential?.node.label ?? draft.factorioCredentialSource.node_name} / ${selectedCredential?.source.label ?? draft.factorioCredentialSource.app_name} · ${draft.factorioCredential === 'factorio_token' ? 'Token' : 'Account password'}`,
      });
    for (const field of installFields(recipe, draft))
      items.push({
        label: field.label,
        value: payload.inputs?.[field.key] ? 'ready' : 'not supplied',
      });
    return items;
  });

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
    visibleInputs = {};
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
    visibleInputs = {};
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
          <div class="wizard-title">
            <h2 bind:this={heading} tabindex="-1">
              {step === 'node'
                ? 'Choose a node'
                : step === 'app'
                  ? 'Choose a game'
                  : step === 'review'
                    ? 'Review install'
                    : stepLabels[step]}
            </h2>
          </div>
          {#if headerStatus || (fieldStep && recipe)}
            <div class="wizard-meta heading-meta">
              <span class="muted wizard-node" title={node?.label}>{node?.label}</span>
              {#if recipe}<p class="muted selected-app" title={recipe.label}>
                  <AppIcon scope={recipe.scope} size="small" /><span class="game-label"
                    >{recipe.label}</span
                  >
                </p>{/if}
              {#if headerStatus}<div class="wizard-status" role="status" aria-atomic="true">
                  <span
                    class="status-message"
                    class:busy={headerStatus.tone === 'busy'}
                    class:error={headerStatus.tone === 'error'}
                    class:warning={headerStatus.tone === 'warning'}
                    title={headerStatus.detail ?? headerStatus.label}
                  >
                    <span class="status-icon" class:spinning={headerStatus.tone === 'busy'}
                      ><Icon name={statusIcons[headerStatus.tone]} /></span
                    >
                    <span class="wizard-status-text">{headerStatus.label}</span>
                  </span>
                </div>{/if}
            </div>
          {/if}
          {#if previousStep}
            <div class="panel-actions action-group wizard-back">
              <button
                class="secondary"
                disabled={locked}
                onclick={() => {
                  if (previousStep) goTo(previousStep);
                }}><Icon name="arrow-left" />Back</button
              >
            </div>
          {/if}
          {#if fieldStep && recipe && draft}
            <div class="panel-actions action-group wizard-next">
              {#if step === 'server'}
                <button type="submit" form={`${releaseHintId}-server`} disabled={locked}
                  ><Icon name="check" /><span>Review install</span></button
                >
              {:else if step === 'review'}
                <button
                  class="primary"
                  disabled={locked ||
                    accessError !== null ||
                    !availability ||
                    availability.blocked ||
                    !!availabilityError}
                  onclick={startInstall}
                  ><Icon name="download" /><span
                    >{pending === 'start' ? 'Starting install…' : 'Install'}</span
                  ></button
                >
              {:else}
                <button
                  disabled={pending === 'release' ||
                    (step === 'requirements' &&
                      credentialsLoading &&
                      draft.factorioAuthenticationSource === 'existing')}
                  onclick={step === 'release' ? nextFromRelease : nextFromRequirements}
                  >Next<Icon name="arrow-right" /></button
                >
              {/if}
            </div>
          {/if}
        </div>
        {#if step === 'node'}
          <div class="choices">
            {#each configuration.nodes as available}<button
                class="choice secondary node-choice"
                aria-pressed={available.node_name === nodeName}
                onclick={() => chooseNode(available.node_name)}
                >{#if available.avatar_uri}<span class="choice-artwork"
                    ><img src={available.avatar_uri} alt="" referrerpolicy="no-referrer" /></span
                  >{/if}<span class="choice-label">
                  <strong style:color={available.color_hex ?? undefined}>{available.label}</strong>
                  {#if available.label.toLowerCase() !== available.node_name.toLowerCase()}<span
                      class="muted">{available.node_name}</span
                    >{/if}
                </span></button
              >{/each}
          </div>
        {:else if step === 'app'}
          {#if pending === 'catalog'}<p role="status">
              Loading app choices…
            </p>{:else if catalog?.recipes.length}<div class="choices">
              {#each catalog.recipes as available}<button
                  class="choice secondary app-choice"
                  onclick={() => chooseRecipe(available)}
                  ><span class="choice-artwork"
                    ><AppIcon scope={available.scope} size="large" /></span
                  ><strong class="choice-label">{available.label}</strong></button
                >{/each}
            </div>{:else if catalog}<p class="muted">This node has no installable apps.</p>{/if}
        {:else if recipe && draft}
          {#if step === 'release'}
            <fieldset
              class="step-fields"
              class:two-columns={recipe.profiles.length > 1 && !profile?.steam_branch_id}
              disabled={pending === 'release' || locked}
            >
              {#if recipe.profiles.length > 1}<label class="step-field"
                  ><span>Installation</span><select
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
                <label class="step-field"
                  ><span>Optional ZIP path on {node?.label}</span><input
                    bind:value={draft.archiveSource}
                  /></label
                >
                <p class="muted">
                  Leave blank to download the official release, or supply the absolute path to a
                  complete ZIP already on this node.
                </p>
              {:else}
                <div class="step-field">
                  <div class="release-field-heading">
                    <label for={`${releaseHintId}-branch`}>Release branch</label>
                    {@render releaseBadge()}
                  </div>
                  <select
                    id={`${releaseHintId}-branch`}
                    bind:value={draft.branch}
                    aria-describedby={releaseIndicator ? releaseHintId : undefined}
                  >
                    {#each branches as branch}<option value={branch.branch_id}
                        >{branch.label}</option
                      >{/each}
                  </select>
                </div>
              {/if}
            </fieldset>
          {:else if step === 'requirements'}
            <div class="step-fields">
              <p class="muted">
                These values configure the new server. Secret values are never shown again here.
              </p>
              {#if recipe.scope === 'factorio'}
                <div class="step-field">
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
                  <div class="step-field">
                    <label for={`${releaseHintId}-authentication-source`}
                      >Authentication source</label
                    >
                    <select
                      id={`${releaseHintId}-authentication-source`}
                      value={draft.factorioAuthenticationSource}
                      onchange={(event) => {
                        if (!draft) return;
                        const source =
                          event.currentTarget.value === 'existing' ? 'existing' : 'manual';
                        setFactorioAuthentication(
                          changeFactorioAuthenticationSource(draft, source),
                        );
                        if (source === 'existing') void loadCredentialSources();
                      }}
                    >
                      <option value="manual">Enter manually</option>
                      <option value="existing">Copy from existing instance</option>
                    </select>
                  </div>
                  {#if draft.factorioAuthenticationSource === 'existing'}
                    <div class="step-field">
                      <label for={`${releaseHintId}-credential-instance`}
                        >Existing Factorio instance</label
                      >
                      <select
                        id={`${releaseHintId}-credential-instance`}
                        value={selectedCredential?.key ?? ''}
                        aria-describedby={`${releaseHintId}-credential-help`}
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
                          >{credentialsLoading
                            ? 'Loading instances…'
                            : credentialGroups.length
                              ? 'Choose an instance'
                              : 'No instances available'}</option
                        >
                        {#each credentialGroups as { node: sourceNode, choices }}
                          <optgroup label={sourceNode.label}>
                            {#if sourceNode.unavailable_reason}
                              <option disabled>{sourceNode.unavailable_reason}</option>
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
                      <div class="field-help" id={`${releaseHintId}-credential-help`}>
                        {#if selectedCredential}<p class="muted">
                            Node: {selectedCredential.node.label} · Username: {selectedCredential
                              .source.username}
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
                    </div>
                  {/if}
                  {#if draft.factorioAuthenticationSource === 'manual' || selectedCredential}
                    <div class="step-field">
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
              {#each installFields(recipe, draft) as field}
                {@const hasHelp = !!(
                  field.help_text ||
                  field.game_server_login_token_app_id ||
                  (field.action_label && field.action_url)
                )}
                <div class="step-field">
                  <label for={`${releaseHintId}-${field.key}`}>{field.label}</label>
                  <div class="requirement-input">
                    <input
                      id={`${releaseHintId}-${field.key}`}
                      type={field.kind === 'password' && !visibleInputs[field.key]
                        ? 'password'
                        : 'text'}
                      bind:value={draft.inputs[field.key]}
                      required={field.required ||
                        (recipe.scope === 'factorio' && draft.publicListing)}
                      autocomplete="off"
                      aria-describedby={hasHelp ? `${releaseHintId}-${field.key}-help` : undefined}
                    />
                    {#if field.kind === 'password'}
                      {@const visibilityLabel = `${visibleInputs[field.key] ? 'Hide' : 'Show'} ${field.label}`}
                      <button
                        class="icon-button"
                        type="button"
                        aria-label={visibilityLabel}
                        title={visibilityLabel}
                        aria-controls={`${releaseHintId}-${field.key}`}
                        onclick={() => (visibleInputs[field.key] = !visibleInputs[field.key])}
                        ><Icon name={visibleInputs[field.key] ? 'eye-off' : 'eye'} /></button
                      >
                    {/if}
                  </div>
                  {#if hasHelp}
                    <div class="field-help" id={`${releaseHintId}-${field.key}-help`}>
                      {#if field.help_text}<p class="muted">
                          {field.help_text}
                        </p>{/if}{#if field.game_server_login_token_app_id}<p class="muted">
                          Required Steam App ID: {field.game_server_login_token_app_id}
                        </p>{/if}{#if field.action_label && field.action_url}<a
                          href={field.action_url}
                          target="_blank"
                          rel="noopener noreferrer">{field.action_label}</a
                        >{/if}
                    </div>
                  {/if}
                </div>{/each}
            </div>
          {:else if step === 'server'}
            <form
              id={`${releaseHintId}-server`}
              onsubmit={(event) => {
                event.preventDefault();
                void review();
              }}
            >
              <fieldset class="step-fields" disabled={locked}>
                <div class="fields">
                  <label class="step-field"
                    ><span>Server name</span><input
                      bind:value={draft.friendlyName}
                      required
                    /></label
                  ><label class="step-field"
                    ><span>Game port</span><input
                      bind:value={draft.port}
                      inputmode="numeric"
                    /></label
                  >
                </div>
                <p class="muted">
                  Some games reserve related network ports as part of their server setup.
                </p>
                {#if recipe.scope === 'factorio'}<p class="muted">
                    Installation checks a disposable world.
                  </p>{/if}
                <button
                  class="secondary step-action"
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
                    <label class="step-field"
                      ><span>Instance ID</span><input
                        bind:value={draft.instanceKey}
                        oninput={() => {
                          if (draft) draft.identityCustomized = true;
                        }}
                        required
                      /></label
                    ><label class="step-field"
                      ><span>Install folder</span><input
                        bind:value={draft.subfolder}
                        oninput={() => {
                          if (draft) draft.identityCustomized = true;
                        }}
                        required
                      /></label
                    >
                  </div>
                  {#if draft.identityCustomized}<button
                      class="secondary step-action"
                      type="button"
                      onclick={() => {
                        if (draft && recipe) {
                          draft.instanceKey = recipe.default_instance_key;
                          draft.subfolder = recipe.default_subfolder;
                          draft.identityCustomized = false;
                        }
                      }}><Icon name="undo" />Reset suggested IDs</button
                    >{/if}{/if}
              </fieldset>
            </form>
          {:else if step === 'review'}
            <div class="step-fields">
              <p class="muted">Check these choices before the installer begins.</p>
              <dl>
                {#each reviewItems as { label, value }}<div>
                    <dt>{label}</dt>
                    <dd>{value}</dd>
                  </div>{/each}
              </dl>
            </div>
          {/if}
        {/if}
      </section>
    {/if}
  </div>
</AppShell>

<style>
  .installer {
    --wizard-unit: 4px;
    --wizard-gap: calc(2 * var(--wizard-unit));
    --wizard-padding: calc(3 * var(--wizard-unit));
    --wizard-line-height: calc(5 * var(--wizard-unit));
    --wizard-heading-line-height: calc(6 * var(--wizard-unit));
    --wizard-choice-size: calc(15 * var(--wizard-unit));
    --wizard-control-padding: calc((var(--control-height) - var(--wizard-line-height)) / 2);
    padding-block: 0 var(--wizard-padding);
  }
  .wizard,
  .wizard :is(.muted, .notice) {
    line-height: var(--wizard-line-height);
  }
  .wizard button:not(.choice) {
    gap: var(--wizard-gap);
    font-size: 0.75rem;
    line-height: var(--wizard-line-height);
  }
  .wizard button:not(.choice, .icon-button) {
    padding-block: calc(var(--wizard-control-padding) - var(--wizard-button-border, 1px));
    white-space: normal;
  }
  .panel-actions,
  .step-action {
    --wizard-button-border: 0px;
  }
  .wizard-header {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto minmax(0, 1fr);
    align-items: stretch;
    gap: 0;
    margin-block-start: 0;
  }
  .status-message,
  .status-icon,
  .release-indicator {
    display: inline-flex;
    align-items: center;
    justify-content: center;
  }
  .status-message {
    min-width: 0;
    max-width: 100%;
    gap: var(--wizard-gap);
    color: var(--mod-positive-text);
    font-size: 0.8rem;
  }
  .status-icon {
    flex: none;
  }
  .wizard-node {
    min-width: 0;
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
  }
  .game-label,
  .wizard-status-text {
    min-width: 0;
    overflow-wrap: anywhere;
  }
  .game-label {
    text-align: center;
  }
  .wizard-status-text {
    text-align: end;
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
  .release-summary {
    display: flex;
    align-items: center;
    gap: var(--wizard-padding);
  }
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
  .installer,
  .wizard,
  .status-panel,
  .page-intro,
  fieldset,
  form,
  .step-fields {
    display: grid;
    gap: var(--layout-gap);
  }
  .wizard {
    gap: 0;
  }
  .wizard .steps {
    margin-bottom: 0;
  }
  .wizard-header .wizard-title {
    grid-column: 2;
    grid-row: 1;
    align-self: center;
    min-height: var(--control-height);
    padding: calc((var(--control-height) - var(--wizard-heading-line-height)) / 2) var(--wizard-gap);
    text-align: center;
  }
  .wizard-title h2 {
    line-height: var(--wizard-heading-line-height);
  }
  .wizard-header .panel-actions {
    grid-row: 1;
    max-width: 100%;
    margin-inline: 0;
    border-inline-start: 0;
  }
  .wizard-header .wizard-back {
    grid-column: 1;
    justify-self: start;
    border-inline-end: 1px solid var(--mod-border);
  }
  .wizard-header .wizard-next {
    grid-column: 3;
    justify-self: end;
    border-inline-start: 1px solid var(--mod-border);
  }
  .wizard-header .panel-actions > button {
    gap: var(--wizard-unit);
    padding-inline: var(--wizard-gap);
  }
  .wizard-header .wizard-meta {
    display: grid;
    grid-template-columns: minmax(0, 1fr) minmax(0, 2fr) minmax(0, 1fr);
    grid-column: 1 / -1;
    grid-row: 2;
    align-items: center;
    gap: var(--wizard-gap);
    min-height: calc(var(--control-height) + 1px);
    margin: 0;
    padding: var(--wizard-control-padding) var(--wizard-padding);
    border-top: 1px solid var(--mod-border);
  }
  .wizard-node {
    grid-column: 1;
    grid-row: 1;
  }
  .wizard-meta .selected-app {
    grid-column: 2;
    grid-row: 1;
    justify-self: center;
    min-width: 0;
    max-width: 100%;
  }
  .wizard-status {
    display: flex;
    align-items: center;
    justify-content: end;
    grid-column: 3;
    grid-row: 1;
    justify-self: end;
    min-width: 0;
    max-width: 100%;
  }
  .wizard .choices,
  .wizard .step-fields,
  .wizard > p {
    margin: 0 calc(-1 * var(--panel-padding)) calc(-1 * var(--panel-padding));
    border: 0;
  }
  .wizard > p {
    padding: var(--wizard-padding);
  }
  .page-intro {
    gap: var(--wizard-unit);
  }
  .page-intro h1 {
    font-size: clamp(1.5rem, 3vw, 2rem);
  }
  .step-fields.two-columns {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    align-items: stretch;
  }
  .step-fields {
    gap: 1px;
    background: var(--mod-border);
  }
  .step-field {
    display: grid;
    min-width: 0;
    gap: 0;
    background: var(--mod-card);
  }
  .step-field > :is(span, label) {
    padding: var(--wizard-gap) var(--wizard-padding) 0;
  }
  .step-field select,
  .step-field input {
    height: var(--control-height);
    padding: var(--wizard-control-padding) var(--wizard-padding);
    border: 0;
    background: transparent;
    font-weight: 600;
    line-height: var(--wizard-line-height);
  }
  .step-field :is(option, optgroup) {
    color: var(--mod-text);
    background: var(--mod-card);
  }
  .step-field option:disabled {
    color: var(--mod-muted);
  }
  .requirement-input {
    display: flex;
  }
  .requirement-input > input {
    flex: 1;
    min-width: 0;
  }
  .requirement-input > button {
    padding: 0;
    border: 0;
    color: var(--mod-muted);
    background: transparent;
  }
  .requirement-input > button:hover {
    color: var(--mod-accent-text);
    background: var(--mod-accent-wash);
  }
  .requirement-input > button:focus-visible {
    outline-offset: -2px;
  }
  .release-field-heading {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--wizard-gap);
    padding: var(--wizard-gap) var(--wizard-padding) 0;
  }
  .release-field-heading .release-indicator {
    width: auto;
    height: auto;
  }
  .step-fields > :is(.release-summary, p) {
    background: var(--mod-card);
    padding: var(--wizard-padding);
  }
  .step-field:is(:hover, :focus-within) {
    background: var(--mod-card-2);
  }
  .step-field:has(:focus-visible) {
    outline: 2px solid var(--mod-accent);
    outline-offset: -2px;
  }
  .step-field :is(select, input):focus-visible {
    outline: none;
  }
  .field-help {
    display: grid;
    gap: var(--wizard-gap);
    padding: 0 var(--wizard-padding) var(--wizard-padding);
  }
  .field-help > button {
    justify-self: start;
  }
  .step-fields .fields {
    gap: 1px;
  }
  .step-action {
    border: 0;
    background: var(--mod-card);
    font-size: 0.75rem;
  }
  .step-action:hover:enabled {
    background: var(--mod-accent-wash);
  }
  .install-log summary {
    cursor: pointer;
    font-size: 0.85rem;
  }
  .install-log textarea {
    margin-top: var(--wizard-gap);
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
    gap: var(--wizard-gap);
    flex: 1 1 auto;
    min-width: 0;
    min-height: calc(var(--control-height) + 1px);
    padding: var(--wizard-gap) var(--wizard-padding);
    border-inline-end: 1px solid var(--mod-border);
    border-bottom: 1px solid var(--mod-border);
  }
  .steps li > span {
    display: grid;
    place-items: center;
    flex: none;
    width: var(--wizard-heading-line-height);
    height: var(--wizard-heading-line-height);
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
    gap: var(--wizard-padding);
  }
  .choices {
    gap: 0;
  }
  .choice {
    display: flex;
    align-items: center;
    justify-content: flex-start;
    gap: 0;
    padding: 0;
    min-height: var(--wizard-choice-size);
    text-align: left;
  }
  .choice:hover:enabled {
    background: var(--mod-accent-wash);
  }
  .choice-label {
    display: grid;
    gap: var(--wizard-unit);
    min-width: 0;
    padding: calc((var(--wizard-choice-size) - var(--wizard-heading-line-height)) / 2)
      var(--wizard-padding);
    font-size: 1rem;
    line-height: var(--wizard-heading-line-height);
    white-space: normal;
  }
  .choice-label .muted {
    line-height: var(--wizard-line-height);
  }
  .choice-artwork {
    position: relative;
    display: grid;
    place-items: center;
    align-self: stretch;
    flex: none;
    width: var(--wizard-choice-size);
    background: var(--mod-card-2);
  }
  .selected-app {
    display: flex;
    align-items: center;
    gap: var(--wizard-gap);
  }
  .node-choice img {
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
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
  .field-help a {
    color: var(--mod-accent-text);
    font-size: 0.85rem;
  }
  .progress-row {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: calc(4 * var(--wizard-unit));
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
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 1px;
    margin: 0;
  }
  dl > div {
    display: grid;
    align-content: start;
    gap: 0;
    min-width: 0;
    background: var(--mod-card);
    overflow-wrap: anywhere;
  }
  dl > div:last-child:nth-child(odd) {
    grid-column: 1 / -1;
  }
  dt {
    margin: 0;
    padding: var(--wizard-gap) var(--wizard-padding) 0;
    color: var(--mod-muted);
    font-size: 0.75rem;
    font-weight: 600;
  }
  dd {
    min-height: var(--control-height);
    padding: var(--wizard-control-padding) var(--wizard-padding);
    margin: 0;
    font-size: 0.85rem;
    font-weight: 600;
  }
  h2:focus {
    outline: none;
  }
  @media (max-width: 600px) {
    .wizard-header .wizard-meta {
      grid-template-columns: minmax(0, 1fr) minmax(0, 4fr) minmax(0, 1fr);
    }
    .wizard-status {
      grid-column: 1 / -1;
      grid-row: 2;
    }
    .choices,
    .fields,
    .step-fields.two-columns,
    dl {
      grid-template-columns: 1fr;
    }
  }
</style>
