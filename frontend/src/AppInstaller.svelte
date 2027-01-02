<script lang="ts">
  import ErrorToast from './lib/notifications/ErrorToast.svelte';
  import { onMount, tick, untrack } from 'svelte';
  import AppIcon, { type AppIconSize } from './lib/AppIcon.svelte';
  import { minecraftSoftwareLabel } from './lib/app-icons';
  import AppShell from './lib/AppShell.svelte';
  import LoaderBuildPicker from './lib/LoaderBuildPicker.svelte';
  import JavaPicker from './lib/JavaPicker.svelte';
  import SelectionLabel from './lib/SelectionLabel.svelte';
  import Slider from './lib/Slider.svelte';
  import Avatar from './lib/Avatar.svelte';
  import ReleaseIndicator from './lib/ReleaseIndicator.svelte';
  import { orderedBranches } from './lib/releases';
  import Icon, { type IconName } from './lib/Icon.svelte';
  import {
    api,
    ApiError,
    errorMessage,
    readSignal,
    sessionExpired,
    validatedData,
  } from './lib/api';
  import {
    changeFactorioAccess,
    changeAuthenticationSource,
    changeFactorioCredential,
    changeInstallProfile,
    clearInstallSecrets,
    credentialScope,
    credentialLabels,
    installDraft,
    installerSteps,
    installFields,
    installRequest,
    MAX_PORT,
    minecraftHeapScale,
    softwareNames,
    softwareChoices,
    type SoftwareChoice,
    type InstallableLoader,
    type LoaderCatalog,
    refreshInstallDraft,
    releaseKind,
    releaseLabel,
    selectedProfile,
    selectCredentialSource,
    stepHeadings,
    stepLabels,
    stepMinecraftHeap,
    validMinecraftHeap,
    validateRequirements,
    type InstallerCredentialNode,
    type InstallAvailability,
    type InstallCatalog,
    type InstallDraft,
    type InstallerConfiguration,
    type InstallerStep,
    type InstallJob,
    type InstallRecipe,
  } from './lib/installer';
  import type { InstallerPreview } from './lib/notice-previews';
  import { notificationsFor, retryNotices } from './lib/notifications';
  import { redirectToSignIn } from './lib/signin';

  let { preview: initialPreview }: { preview?: InstallerPreview } = $props();
  const preview = untrack(() => initialPreview);
  let configuration = $state.raw<InstallerConfiguration | null>(preview?.configuration ?? null);
  let availability = $state.raw<InstallAvailability | null>(preview?.availability ?? null);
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
  type LoaderLookup =
    | { state: 'loading' }
    | { state: 'failed'; message: string }
    | { state: 'ready'; catalog: LoaderCatalog };
  let loaderLookup = $state.raw<LoaderLookup | null>(null);
  const modLoader = $derived(draft?.minecraft?.mod_loader);
  const loaderReady = $derived(
    !modLoader || (loaderLookup?.state === 'ready' && !!modLoader.version),
  );
  let releaseError = $state<string | null>(preview?.releaseError ?? null);
  let statusError = $state<{ message: string; retryable: boolean } | null>(
    preview?.statusError ?? null,
  );
  let availabilityError = $state<string | null>(preview?.availabilityError ?? null);
  let preflightMessage = $state('');
  let credentialNodes = $state.raw<InstallerCredentialNode[]>([]);
  let credentialsLoading = $state(false);
  let credentialError = $state<string | null>(null);
  let visibleInputs = $state<Partial<Record<keyof InstallDraft['inputs'], boolean>>>({});
  let accessError = $state<'expired' | 'forbidden' | null>(preview?.accessError ?? null);
  let advanced = $state(false);
  let installLogOpen = $state(false);
  let installLogElement = $state<HTMLTextAreaElement>();
  let heading = $state<HTMLHeadingElement>();
  let generation = 0;
  let destroyed = false;
  let pollRequest: AbortController | null = null;
  let pollFailures = 0;
  let pollTimer: ReturnType<typeof setTimeout> | undefined;
  let choiceRequests: AbortController | null = null;
  const STATUS_POLL_MS = 1500;
  const AVAILABILITY_POLL_MS = 5000;
  const MAX_POLL_DELAY_MS = 30000;
  const REQUEST_TIMEOUT_MS = 60000;
  const requests = new AbortController();
  const locked = $derived(pending === 'preflight' || pending === 'start' || !!job?.running);
  const canInstall = $derived(
    !locked && !accessError && !availabilityError && availability?.blocked === false,
  );
  const notifications = $derived(notificationsFor(configuration?.identity.user_id ?? null));
  const feedback = retryNotices(() => notifications, 'installer');
  const steps = $derived(installerSteps(recipe));
  const previousStep = $derived<InstallerStep | null>(steps[steps.indexOf(step) - 1] ?? null);
  const fieldStep = $derived(step !== 'node' && step !== 'app' && step !== 'software');
  const node = $derived(configuration?.nodes.find((node) => node.node_name === nodeName));
  const profile = $derived(recipe && draft ? selectedProfile(recipe, draft.profile) : null);
  const selectedSoftware = $derived(
    draft?.minecraft && step !== 'software' ? (modLoader?.loader ?? 'vanilla') : undefined,
  );
  const appLabel = $derived.by(() => {
    if (selectedSoftware && draft && recipe) {
      const game = step === 'release' ? recipe.label : `${recipe.label} ${draft.branch}`;
      return minecraftSoftwareLabel(game, selectedSoftware);
    }
    return profile && profile.profile !== 'standard' ? profile.label : recipe?.label;
  });
  const installLog = $derived(job?.status.log_lines.join('\n') ?? '');
  const installFailed = $derived(job?.status.state === 'failed');
  const sourceScope = $derived(recipe && draft ? credentialScope(recipe, draft) : null);
  const unavailableNodes = $derived(
    credentialNodes
      .filter((node) => node.unavailable_reason)
      .map((node) => node.label)
      .join(', '),
  );
  const credentialGroups = $derived(
    credentialNodes
      .filter((node) => !node.unavailable_reason && node.sources.length > 0)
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
        node.node_name === draft?.credentialSource?.node_name &&
        source.app_name === draft?.credentialSource?.app_name,
    ),
  );
  const heapLabel = 'Maximum Java heap';
  type ReviewItem = { label: string; value: string };
  const reviewItems = $derived.by((): ReviewItem[] => {
    if (step !== 'review' || !recipe || !draft || !profile) return [];
    const payload = installRequest(recipe, draft, true);
    const items: ReviewItem[] = [
      { label: 'Node', value: node?.label ?? nodeName },
      { label: 'Game', value: recipe.label },
      {
        label: draft.minecraft ? 'Server software' : 'Installation',
        value: modLoader
          ? `${softwareNames[modLoader.loader]} ${modLoader.version}`
          : draft.minecraft
            ? 'Vanilla Java Edition'
            : profile.label,
      },
      {
        label: draft.minecraft ? 'Minecraft version' : 'Release',
        value: releaseLabel(recipe, draft),
      },
      { label: 'Server name', value: payload.friendly_name },
    ];
    if (payload.minecraft?.java_major)
      items.push({ label: 'Java version', value: `Java ${payload.minecraft.java_major}` });
    if (payload.minecraft)
      items.push({ label: heapLabel, value: `${payload.minecraft.max_heap_gib} GiB` });
    items.push({
      label: 'Game port',
      value: String(payload.port ?? recipe.default_port ?? 'Use game default'),
    });
    if (payload.minecraft)
      items.push({ label: 'RCON port', value: String(payload.minecraft.rcon_port) });
    if (recipe.scope === 'beammp') items.push({ label: 'Listing', value: 'Private' });
    if (recipe.scope === 'factorio')
      items.push({
        label: 'Listing',
        value: draft.publicListing ? 'Public' : 'Direct connect only',
      });
    items.push(
      { label: 'Instance ID', value: payload.instance_key },
      { label: 'Install folder', value: payload.subfolder },
    );
    if (payload.minecraft) items.push({ label: 'Minecraft EULA', value: 'Accepted' });
    if (profile.steam_branch_id)
      items.push({ label: 'Archive', value: payload.archive_source || 'Official download' });
    if (draft.credentialSource)
      items.push({
        label: 'Authentication',
        value: `${selectedCredential?.node.label ?? draft.credentialSource.node_name} / ${selectedCredential?.source.label ?? draft.credentialSource.app_name} · ${credentialLabels[draft.credentialKind]}`,
      });
    for (const field of installFields(recipe, draft))
      items.push({
        label: field.label,
        value: payload.inputs?.[field.key] ? 'ready' : 'not supplied',
      });
    return items;
  });

  const software = $derived(recipe ? softwareChoices(recipe) : []);
  const branches = $derived.by(() => {
    if (!recipe) return [];
    if (!draft?.minecraft) return orderedBranches(recipe.branches);
    if (!selectedSoftware) return recipe.branches;
    return software.find((choice) => choice.id === selectedSoftware)?.releases ?? [];
  });
  const branchKind = $derived(recipe && draft ? releaseKind(recipe, draft) : null);
  const javaVersions = $derived(
    draft?.minecraft
      ? branches.find((branch) => branch.branch_id === draft?.branch)?.java_versions
      : undefined,
  );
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
    if (pending === 'release') return { tone: 'busy', label: 'Loading releases' };
    if (pending === 'preflight') return { tone: 'busy', label: 'Checking setup' };
    if (pending === 'start') return { tone: 'busy', label: 'Starting install' };
    if (notice) return { tone: 'error', label: 'Check setup', detail: notice };
    if (step === 'release' && !loaderReady) {
      if (loaderLookup?.state === 'failed') return { tone: 'error', label: 'Builds unavailable' };
      if (loaderLookup?.state === 'ready') return { tone: 'warning', label: 'Choose a build' };
      return { tone: 'busy', label: 'Loading builds' };
    }
    if (step === 'software' || step === 'release') {
      if (!releaseError) return { tone: 'ready', label: 'Releases loaded' };
      return branches.length
        ? { tone: 'warning', label: 'Cached releases', detail: releaseError }
        : { tone: 'error', label: 'Releases unavailable', detail: releaseError };
    }
    if (step === 'review') {
      if (availabilityError)
        return { tone: 'error', label: 'Availability unknown', detail: availabilityError };
      if (!availability) return { tone: 'busy', label: 'Checking availability' };
      if (availability.blocked) return { tone: 'warning', label: 'Installer busy' };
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

  function cancelChoices(): void {
    generation++;
    choiceRequests?.abort();
    choiceRequests = null;
    credentialsLoading = false;
  }

  function goTo(next: InstallerStep): void {
    if (locked) return;
    cancelChoices();
    if (next === 'node' || next === 'app') {
      feedback.clear('releases');
      feedback.clear('choices');
      feedback.clear('credentials');
      recipe = null;
      draft = null;
      loaderLookup = null;
      credentialNodes = [];
      credentialError = null;
      releaseError = null;
      preflightMessage = '';
      advanced = false;
      if (next === 'node') {
        stopPolling();
        nodeName = '';
        availability = null;
        availabilityError = null;
        feedback.clear('availability');
        catalog = null;
      }
    }
    pending = null;
    notice = null;
    step = next;
  }

  function setAuthentication(updated: InstallDraft): void {
    draft = updated;
    visibleInputs = {};
    notice = null;
    credentialError = null;
    if (updated.authenticationSource !== 'existing') {
      if (credentialsLoading) cancelChoices();
      credentialNodes = [];
      feedback.clear('credentials');
    }
  }

  async function loadCredentialSources(): Promise<void> {
    if (credentialsLoading || !sourceScope) return;
    credentialsLoading = true;
    credentialError = null;
    const requestId = generation;
    try {
      const result = validatedData(
        await api.GET('/api/app-installer/{scope}-credential-sources', {
          params: { path: { scope: sourceScope } },
          signal: requestSignal(true),
        }),
      );
      if (destroyed || generation !== requestId) return;
      credentialNodes = result;
      feedback.clear('credentials');
      if (draft?.credentialSource) {
        const source = selectedCredential?.source;
        if (
          !source ||
          source.unavailable_reason ||
          !source.credential_kinds.includes(draft.credentialKind)
        ) {
          draft = { ...draft, credentialSource: null };
          credentialError =
            'The selected authentication is no longer available. Choose another source.';
        }
      }
    } catch (error) {
      if (!destroyed && generation === requestId && draft?.authenticationSource === 'existing') {
        if (sessionExpired(error)) fail(error);
        else
          feedback.show('credentials', errorMessage(error), retryCredentialSources, {
            title: 'Authentication sources unavailable',
          });
      }
    } finally {
      if (generation === requestId) credentialsLoading = false;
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
    stopPolling();
    nodeName = name;
    availability = null;
    availabilityError = null;
    feedback.clear('availability');
    void poll();
    catalog = null;
    recipe = null;
    draft = null;
    job = null;
    advanced = false;
    pending = 'catalog';
    const requestId = generation;
    try {
      const result = validatedData(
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
    recipe = choice;
    draft = installDraft(choice);
    advanced = false;
    await refreshRecipe();
  }

  function showReleaseError(detail: string): void {
    feedback.show(
      'releases',
      branches.length
        ? `Could not refresh releases. Using cached choices. ${detail}`
        : `Could not load releases. ${detail}`,
      refreshRecipe,
      { tone: branches.length ? 'warning' : 'negative' },
    );
  }

  async function refreshRecipe(): Promise<void> {
    if (!recipe || !draft || locked || pending === 'release') return;
    const target = draft.minecraft ? 'software' : 'release';
    if (step !== target) goTo(target);
    const scope = recipe.scope;
    const requestId = ++generation;
    pending = 'release';
    releaseError = null;
    try {
      const result = validatedData(
        await api.GET('/api/app-installer/nodes/{node_name}/apps/{scope}', {
          params: { path: { node_name: nodeName, scope } },
          signal: requestSignal(true),
        }),
      );
      if (destroyed || generation !== requestId || !draft) return;
      if (!result.branches.length) throw new Error('The node returned no releases.');
      draft = refreshInstallDraft(result, draft);
      recipe = result;
      feedback.clear('releases');
    } catch (error) {
      if (!destroyed && generation === requestId) {
        releaseError = errorMessage(error);
        failAccess(error);
        if (!accessError) showReleaseError(releaseError);
      }
    } finally {
      if (generation === requestId) pending = null;
    }
  }

  function chooseSoftware(choice: SoftwareChoice): void {
    const latest = choice.releases[0];
    if (locked || !draft?.minecraft || !latest) return;
    goTo('release');
    changeRelease(latest.branch_id, choice.id === 'vanilla' ? null : choice.id);
  }

  function changeRelease(
    branch: string,
    loader: InstallableLoader | null = modLoader?.loader ?? null,
  ): void {
    if (!draft) return;
    if (draft.minecraft && draft.branch !== branch) delete draft.minecraft.java_major;
    draft.branch = branch;
    if (draft.minecraft) void selectLoader(loader);
  }

  function isBuildList(versions: unknown): versions is string[] {
    return (
      Array.isArray(versions) &&
      versions.every((version: unknown) => typeof version === 'string' && version.trim().length > 0)
    );
  }

  async function selectLoader(loader: InstallableLoader | null): Promise<void> {
    if (!draft?.minecraft) return;
    cancelChoices();
    loaderLookup = loader ? { state: 'loading' } : null;
    if (!loader) {
      delete draft.minecraft.mod_loader;
      return;
    }
    draft.minecraft.mod_loader = { loader, version: '' };
    const requestId = generation;
    try {
      const result = validatedData(
        await api.GET(
          '/api/app-installer/nodes/{node_name}/minecraft/{game_version}/loaders/{loader}',
          {
            params: { path: { node_name: nodeName, game_version: draft.branch, loader } },
            signal: requestSignal(true),
          },
        ),
      );
      if (destroyed || generation !== requestId || !draft?.minecraft?.mod_loader) return;
      if (result.game_version !== draft.branch || result.loader !== loader)
        throw new Error('The node returned builds for a different release or loader.');
      if (!isBuildList(result.stable) || !isBuildList(result.prereleases))
        throw new Error('The node returned an invalid loader build list.');
      if (!result.stable.length && !result.prereleases.length)
        throw new Error(
          `No ${softwareNames[loader]} builds available for Minecraft ${draft.branch}.`,
        );
      loaderLookup = { state: 'ready', catalog: result };
      draft.minecraft.mod_loader.version = result.stable[0] ?? '';
    } catch (error) {
      if (destroyed || generation !== requestId) return;
      loaderLookup = { state: 'failed', message: errorMessage(error) };
      failAccess(error);
    }
  }

  function nextFromRelease(): void {
    if (!recipe || !draft || pending === 'release' || !loaderReady) return;
    if (
      !profile?.steam_branch_id &&
      !recipe.branches.some((branch) => branch.branch_id === draft?.branch)
    ) {
      fail(new Error('Choose an available release.'));
      return;
    }
    goTo(recipe.fields.length ? 'requirements' : 'server');
    if (draft.authenticationSource === 'existing' && !credentialNodes.length)
      void loadCredentialSources();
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
    draft = changeInstallProfile(recipe, draft, value);
  }

  async function review(): Promise<void> {
    if (!recipe || !draft || locked) return;
    notice = null;
    try {
      const payload = installRequest(recipe, draft, true);
      pending = 'preflight';
      const result = validatedData(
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

  function installUrl(id: string): string {
    const url = new URL(window.location.href);
    if (id) {
      url.searchParams.set('node', nodeName);
      url.searchParams.set('job', id);
    } else {
      url.searchParams.delete('node');
      url.searchParams.delete('job');
    }
    return url.href;
  }

  function updateJobUrl(): void {
    window.history.replaceState(null, '', installUrl(jobId));
  }

  async function startInstall(): Promise<void> {
    if (!recipe || !draft || !canInstall) return;
    notice = null;
    try {
      const payload = installRequest(recipe, draft);
      stopPolling();
      pending = 'start';
      const result = validatedData(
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
    stopPolling();
    pending = 'cancel';
    notice = null;
    try {
      job = validatedData(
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
      schedulePoll();
    }
  }

  function stopPolling(): void {
    clearTimeout(pollTimer);
    pollRequest?.abort();
    pollRequest = null;
    pollFailures = 0;
  }

  function schedulePoll(): void {
    clearTimeout(pollTimer);
    if (
      destroyed ||
      accessError ||
      !configuration ||
      !nodeName ||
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
    if (!nodeName || pollRequest || destroyed || accessError || !configuration || document.hidden)
      return;
    if ((job && !job.running) || pending === 'cancel' || pending === 'start') return;
    clearTimeout(pollTimer);
    const current = new AbortController();
    pollRequest = current;
    const signal = AbortSignal.any([requestSignal(), current.signal]);
    try {
      if (jobId) {
        const result = validatedData(
          await api.GET('/api/app-installer/nodes/{node_name}/jobs/{job_id}', {
            params: { path: { node_name: nodeName, job_id: jobId } },
            signal,
          }),
        );
        if (current.signal.aborted) return;
        job = result;
        statusError = null;
        feedback.clear('status');
      } else {
        const result = validatedData(
          await api.GET('/api/app-installer/nodes/{node_name}/availability', {
            params: { path: { node_name: nodeName } },
            signal,
          }),
        );
        if (current.signal.aborted) return;
        availability = result;
        availabilityError = null;
        feedback.clear('availability');
      }
      pollFailures = 0;
    } catch (error) {
      if (current.signal.aborted) return;
      pollFailures++;
      failAccess(error);
      if (accessError) return;
      if (jobId) {
        statusError = {
          message: errorMessage(error),
          retryable: !(
            error instanceof ApiError && [400, 401, 403, 404, 422].includes(error.status)
          ),
        };
        if (error instanceof ApiError && error.status === 404) job = null;
        feedback.show(
          'status',
          `${statusError.message}${statusError.retryable ? ' Progress will reconnect automatically.' : ''}`,
          poll,
          { title: 'Install progress unavailable' },
        );
      } else {
        availabilityError = errorMessage(error);
        feedback.show(
          'availability',
          `Install availability could not be checked: ${availabilityError}`,
          poll,
        );
      }
    } finally {
      if (pollRequest === current) {
        pollRequest = null;
        schedulePoll();
      }
    }
  }

  function newInstall(): void {
    if (pending) return;
    jobId = '';
    job = null;
    installLogOpen = false;
    statusError = null;
    feedback.clear('status');
    goTo('node');
    updateJobUrl();
  }

  async function load(): Promise<void> {
    pending = 'config';
    notice = null;
    try {
      configuration = validatedData(
        await api.GET('/api/app-installer/config', { signal: readSignal(requests.signal) }),
      );
      feedback.clear('config');
      accessError = null;
      const query = new URLSearchParams(window.location.search);
      jobId = query.get('job') ?? '';
      nodeName = query.get('node') ?? '';
      if (jobId && !nodeName) {
        jobId = '';
        throw new Error('This install link is missing its node.');
      }
      if (jobId) void poll();
      else if (nodeName) {
        const selected = nodeName;
        nodeName = '';
        await chooseNode(selected);
      }
    } catch (error) {
      fail(error, 'installer', load);
    } finally {
      pending = null;
    }
  }

  onMount(() => {
    if (preview?.releaseError) showReleaseError(preview.releaseError);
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
      stopPolling();
      document.removeEventListener('visibilitychange', visibilityChanged);
      requests.abort();
      choiceRequests?.abort();
    };
  });
</script>

<svelte:head><title>App Installer · Yukibot</title></svelte:head>

{#snippet appChoice(choice: InstallRecipe | SoftwareChoice)}
  {@const game = 'scope' in choice}
  {@const label = game ? choice.label : softwareNames[choice.id]}
  {@const versionsId = game ? undefined : `${releaseHintId}-${choice.id}`}
  <button
    type="button"
    class="choice secondary app-choice"
    aria-label={label}
    aria-describedby={versionsId}
    onclick={() => (game ? chooseRecipe(choice) : chooseSoftware(choice))}
  >
    <span class="choice-artwork">
      <AppIcon
        scope={game ? choice.scope : 'minecraft'}
        software={game ? undefined : choice.id}
        size="large"
      />
    </span>
    <span class="choice-label">
      <strong>{label}</strong>
      {#if !game}
        <span class="muted" id={versionsId}>
          <span class="sr-only">Supported Minecraft versions</span>
          {choice.releases.map((release) => release.branch_id).join('\u00a0· ')}
        </span>
      {/if}
    </span>
  </button>
{/snippet}

<AppShell
  identity={configuration?.identity ?? null}
  currentPage="/mod-web/app-installer"
  pageTitle="App Installer"
  liveTransfers={!preview}
>
  <div class="installer">
    {#if notice}<ErrorToast title="App Installer" message={notice} />{/if}
    {#if pending === 'config'}<section class="panel" role="status">Loading installer…</section>
    {:else if configuration && jobId}
      <section class="panel panel-stack status-panel" aria-label="Install status">
        <div class="status-heading panel-heading">
          <h2 class="selected-app">
            {#if job}<AppIcon
                scope={job.status.scope}
                profile={draft?.profile ?? job.status.profile}
                software={job.status.minecraft_loader ?? selectedSoftware}
                size="small"
              />{/if}Install status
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
            {#if job.running}<button class="secondary" onclick={newInstall} disabled={!!pending}>
                <Icon name="arrow-left" />Choose another node</button
              >{/if}
            {#if job.app_url}<a href={job.app_url}>Open app</a>{/if}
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
        <h2 id="installer-unavailable-heading">Another install is active</h2>
        <p class="muted">{node?.label ?? nodeName} is busy. You can install on another node.</p>
        <div class="actions action-group">
          <button onclick={() => goTo('node')}><Icon name="arrow-left" />Choose another node</button
          >
          {#if availability.job_id}
            <a href={installUrl(availability.job_id)}>View active install</a>
          {/if}
        </div>
      </section>
    {:else if configuration}
      <section
        class="panel panel-stack wizard"
        class:minecraft={!!draft?.minecraft}
        aria-busy={pending !== null}
      >
        <ol class="steps" aria-label="Installation steps">
          {#each steps as item, index}<li
              class:current={step === item}
              class:complete={index < steps.indexOf(step)}
              aria-current={step === item ? 'step' : undefined}
            >
              <span>{index + 1}</span>{stepLabels[item]}
            </li>{/each}
        </ol>
        {#snippet selectedIcon(size: AppIconSize)}
          <AppIcon
            scope={recipe?.scope}
            profile={draft?.profile}
            software={selectedSoftware}
            {size}
          />
        {/snippet}
        {#snippet wizardStatus()}
          {#if headerStatus}
            <div class="wizard-status" role="status" aria-atomic="true">
              <span
                class="status-message"
                class:busy={headerStatus.tone === 'busy'}
                class:error={headerStatus.tone === 'error'}
                class:warning={headerStatus.tone === 'warning'}
                data-tooltip={headerStatus.detail ?? headerStatus.label}
              >
                <Icon name={statusIcons[headerStatus.tone]} spin={headerStatus.tone === 'busy'} />
                <span class="wizard-status-text">{headerStatus.label}</span>
              </span>
            </div>
          {/if}
        {/snippet}
        <div class="wizard-header panel-heading" class:review={step === 'review'}>
          <div class="wizard-title">
            <h2 bind:this={heading} tabindex="-1">
              {stepHeadings[step]}
            </h2>
          </div>
          {#if headerStatus || recipe}
            <div class="wizard-meta heading-meta">
              <span class="muted wizard-node" data-tooltip={node?.label}>{node?.label}</span>
              {#if recipe}<p class="muted selected-app" data-tooltip={appLabel}>
                  {@render selectedIcon('small')}<span class="game-label">{appLabel}</span>
                </p>{/if}
              {#if step !== 'review'}{@render wizardStatus()}{/if}
            </div>
          {/if}
          {#if step === 'review'}
            <div class="review-summary">
              <p class="muted">
                {#if draft?.minecraft}
                  Check the whitelist in Settings before you start the server.
                {:else}
                  Check these choices before the installer begins.
                {/if}
              </p>
              {@render wizardStatus()}
            </div>
          {/if}
          {#if step === 'app' && availability?.job_id}
            <a href={installUrl(availability.job_id)}>View last install</a>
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
                {@const starting = pending === 'start'}
                <button
                  class="primary install"
                  data-scope={recipe.scope}
                  data-profile={draft.profile}
                  aria-label={starting ? headerStatus?.label : undefined}
                  aria-busy={starting}
                  disabled={!canInstall}
                  onclick={startInstall}
                >
                  <span class="install-art">{@render selectedIcon('medium')}</span>
                  <span class="install-label">
                    <Icon name={starting ? 'spinner' : 'download'} spin={starting} />
                    {#if starting}
                      <span>Starting<span class="install-detail">{' install'}</span>…</span>
                    {:else}Install{/if}
                  </span>
                </button>
              {:else}
                <button
                  disabled={pending === 'release' ||
                    (step === 'release' && (!branches.length || !loaderReady)) ||
                    (step === 'requirements' &&
                      credentialsLoading &&
                      draft.authenticationSource === 'existing')}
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
                    ><Avatar src={available.avatar_uri} /></span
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
              {#each catalog.recipes as available}
                {@render appChoice(available)}
              {/each}
            </div>{:else if catalog}<p class="muted">This node has no installable apps.</p>{/if}
        {:else if recipe && draft}
          {#if step === 'software'}
            {#if pending === 'release'}
              <p role="status">Loading server software…</p>
            {:else if software.length}
              <div class="choices">
                <p class="muted">
                  Choose Vanilla to play without mods.
                  {#if software.length > 1}
                    For a modpack, match its loader and Minecraft version.
                  {/if}
                </p>
                {#each software as choice (choice.id)}
                  {@render appChoice(choice)}
                {/each}
              </div>
            {:else if releaseError}
              <button class="secondary" onclick={refreshRecipe}>
                <Icon name="refresh" />Retry release lookup
              </button>
            {/if}
          {:else if step === 'release'}
            <fieldset
              class="step-fields"
              class:field-grid={!!modLoader ||
                (recipe.profiles.length > 1 && !profile?.steam_branch_id)}
              aria-busy={loaderLookup?.state === 'loading'}
              disabled={pending === 'release' || locked}
            >
              {#if recipe.profiles.length > 1}<label class="field-cell"
                  ><span class="field-label">Installation</span><select
                    value={draft.profile}
                    onchange={(event) => changeProfile(event.currentTarget.value)}
                    >{#each recipe.profiles as available}<option value={available.profile}
                        >{available.label}</option
                      >{/each}</select
                  ></label
                >{/if}
              {#if profile?.steam_branch_id}<div class="release-summary">
                  <p>{releaseLabel(recipe, draft)}</p>
                  {#if branchKind}<ReleaseIndicator kind={branchKind} hintId={releaseHintId} />{/if}
                </div>
                <p class="muted">
                  Fresh installation. Game and overhaul updates are deferred for this profile.
                </p>
                <label class="field-cell"
                  ><span class="field-label">Optional ZIP path on {node?.label}</span><input
                    bind:value={draft.archiveSource}
                  /></label
                >
                <p class="muted">
                  Leave blank to download the official release, or supply the absolute path to a
                  complete ZIP already on this node.
                </p>
              {:else if !branches.length}
                {#if releaseError}
                  <button class="secondary" onclick={refreshRecipe}>
                    <Icon name="refresh" />Retry release lookup
                  </button>
                {/if}
              {:else}
                <div class="field-cell">
                  <div class="field-heading release-field-heading">
                    <label for={`${releaseHintId}-branch`}>
                      {draft.minecraft
                        ? 'Minecraft version'
                        : recipe.scope === 'beammp'
                          ? 'Release version'
                          : 'Release branch'}
                    </label>
                    {#if branchKind}<ReleaseIndicator
                        kind={branchKind}
                        hintId={releaseHintId}
                        compact
                      />{/if}
                  </div>
                  <select
                    id={`${releaseHintId}-branch`}
                    value={draft.branch}
                    onchange={(event) => changeRelease(event.currentTarget.value)}
                    aria-describedby={branchKind ? releaseHintId : undefined}
                  >
                    {#each branches as branch}<option value={branch.branch_id}
                        >{branch.label}</option
                      >{/each}
                  </select>
                </div>
                {#if draft.minecraft}
                  {#if modLoader}
                    {#if loaderLookup?.state === 'failed'}
                      <div class="loader-status">
                        <p role="alert">{loaderLookup.message}</p>
                        <button
                          class="secondary step-action"
                          onclick={() => modLoader && selectLoader(modLoader.loader)}
                          ><Icon name="refresh" />Retry loader lookup</button
                        >
                      </div>
                    {:else if loaderLookup?.state === 'ready'}
                      <LoaderBuildPicker
                        catalog={loaderLookup.catalog}
                        bind:value={modLoader.version}
                      />
                    {:else}
                      <div class="loader-status">
                        <p role="status">Loading {softwareNames[modLoader.loader]} builds…</p>
                      </div>
                    {/if}
                  {/if}
                  {#if javaVersions?.length}
                    <JavaPicker versions={javaVersions} bind:value={draft.minecraft.java_major} />
                  {/if}
                  <p class="muted field-cell-wide">
                    The node installs Java. Minecraft creates the world on first start.
                    {#if modLoader}
                      Add compatible mods in the Mods tab before then.
                    {/if}
                  </p>
                {/if}
              {/if}
            </fieldset>
          {:else if step === 'requirements'}
            <div class="step-fields">
              <p class="muted">The review hides keys, tokens and passwords.</p>
              {#if recipe.scope === 'factorio'}
                <div class="field-cell">
                  <label class="field-label" for={`${releaseHintId}-listing`}>Server listing</label>
                  <select
                    id={`${releaseHintId}-listing`}
                    value={draft.publicListing ? 'public' : 'direct'}
                    onchange={(event) => {
                      if (draft)
                        setAuthentication(
                          changeFactorioAccess(draft, event.currentTarget.value === 'public'),
                        );
                    }}
                  >
                    <option value="direct">Direct connect only</option>
                    <option value="public">Public listing</option>
                  </select>
                </div>
              {/if}
              {#if sourceScope}
                <div class="field-cell">
                  <label class="field-label" for={`${releaseHintId}-authentication-source`}
                    >Authentication source</label
                  >
                  <select
                    id={`${releaseHintId}-authentication-source`}
                    value={draft.authenticationSource}
                    onchange={(event) => {
                      if (!draft) return;
                      const source =
                        event.currentTarget.value === 'existing' ? 'existing' : 'manual';
                      setAuthentication(changeAuthenticationSource(draft, source));
                      if (source === 'existing') void loadCredentialSources();
                    }}
                  >
                    <option value="manual">Enter manually</option>
                    <option value="existing">Copy from existing instance</option>
                  </select>
                </div>
                {#if draft.authenticationSource === 'existing'}
                  <div class="field-cell">
                    <label class="field-label" for={`${releaseHintId}-credential-instance`}
                      >Existing {recipe.label} instance</label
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
                        setAuthentication(
                          choice
                            ? selectCredentialSource(draft, choice.node.node_name, choice.source)
                            : { ...draft, credentialSource: null },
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
                        </optgroup>
                      {/each}
                    </select>
                    <div class="field-help" id={`${releaseHintId}-credential-help`}>
                      {#if unavailableNodes && !credentialsLoading}
                        <p class="muted">Could not load instances from {unavailableNodes}.</p>
                      {/if}
                      {#if selectedCredential}
                        <p class="muted">
                          Source · {selectedCredential.node.label}
                          {#if selectedCredential.source.username}
                            · {selectedCredential.source.username}
                          {/if}
                        </p>
                      {/if}
                      <p class="muted">
                        The installer copies the credentials once. Later changes do not sync.
                        {#if sourceScope === 'beammp'}Only one server can use this key at a time.{/if}
                      </p>
                      {#if credentialError}<ErrorToast
                          title="App Installer"
                          message={credentialError}
                        />{/if}
                      <button
                        class="secondary"
                        disabled={credentialsLoading}
                        onclick={() => void loadCredentialSources()}
                        ><Icon name="refresh" />Refresh instances</button
                      >
                    </div>
                  </div>
                {/if}
                {#if sourceScope === 'factorio' && (draft.authenticationSource === 'manual' || selectedCredential)}
                  <div class="field-cell">
                    <label class="field-label" for={`${releaseHintId}-authentication`}
                      >Authentication</label
                    >
                    <select
                      id={`${releaseHintId}-authentication`}
                      value={draft.credentialKind}
                      onchange={(event) => {
                        if (draft)
                          setAuthentication(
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
                        disabled={draft.authenticationSource === 'existing' &&
                          !selectedCredential?.source.credential_kinds.includes('factorio_token')}
                        >Token (recommended)</option
                      >
                      <option
                        value="factorio_password"
                        disabled={draft.authenticationSource === 'existing' &&
                          !selectedCredential?.source.credential_kinds.includes(
                            'factorio_password',
                          )}>Account password</option
                      >
                    </select>
                  </div>
                {/if}
              {/if}
              {#each installFields(recipe, draft) as field}
                {@const canReveal = field.kind === 'password' && field.key !== 'beammp_auth_key'}
                {@const hasHelp = !!(
                  field.help_text ||
                  field.game_server_login_token_app_id ||
                  (field.action_label && field.action_url)
                )}
                <div class="field-cell">
                  <label class="field-label" for={`${releaseHintId}-${field.key}`}
                    >{field.label}</label
                  >
                  <div class="control-group">
                    <input
                      id={`${releaseHintId}-${field.key}`}
                      type={canReveal && visibleInputs[field.key] ? 'text' : field.kind}
                      bind:value={draft.inputs[field.key]}
                      required={field.required ||
                        (recipe.scope === 'factorio' && draft.publicListing)}
                      autocomplete="off"
                      aria-describedby={hasHelp ? `${releaseHintId}-${field.key}-help` : undefined}
                    />
                    {#if canReveal}
                      {@const visibilityLabel = `${visibleInputs[field.key] ? 'Hide' : 'Show'} ${field.label}`}
                      <button
                        class="icon-button"
                        type="button"
                        aria-label={visibilityLabel}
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
                <div class="field-grid">
                  <label class="field-cell">
                    <span class="field-label">Server name</span>
                    <input bind:value={draft.friendlyName} required />
                  </label>
                  {#if draft.minecraft}
                    {@const minecraft = draft.minecraft}
                    {@const heap = minecraft.max_heap_gib}
                    {@const validHeap = validMinecraftHeap(heap)}
                    <div class="field-cell">
                      <label class="field-label" for={`${releaseHintId}-heap`}
                        >{heapLabel} (GiB)</label
                      >
                      <div class="control-group heap">
                        <Slider
                          label={heapLabel}
                          scale={minecraftHeapScale}
                          value={validHeap ? heap : NaN}
                          valueText={validHeap ? `${heap} GiB` : 'No valid heap size'}
                          stepCustom={(direction) =>
                            (minecraft.max_heap_gib = stepMinecraftHeap(heap, direction))}
                          update={(value) => (minecraft.max_heap_gib = value)}
                        />
                        <input
                          id={`${releaseHintId}-heap`}
                          type="number"
                          min={minecraftHeapScale.min}
                          step={minecraftHeapScale.step}
                          bind:value={minecraft.max_heap_gib}
                          required
                        />
                      </div>
                    </div>
                  {/if}
                  <label class="field-cell">
                    <span class="field-label">Game port</span>
                    <input bind:value={draft.port} inputmode="numeric" />
                  </label>
                  {#if draft.minecraft}
                    <label class="field-cell">
                      <span class="field-label">RCON port</span>
                      <input
                        type="number"
                        min="1"
                        max={MAX_PORT}
                        bind:value={draft.minecraft.rcon_port}
                        required
                      />
                    </label>
                  {/if}
                </div>
                {#if draft.minecraft}
                  <p class="muted">
                    Use different ports for the game and RCON. Keep the RCON port private.
                  </p>
                  <div class="field-grid agreement">
                    <label class="selection-row">
                      <input type="checkbox" bind:checked={draft.minecraft.accept_eula} required />
                      <SelectionLabel text="I accept the Minecraft EULA" checkmark={false} />
                    </label>
                    <a
                      href="https://www.minecraft.net/en-us/eula"
                      target="_blank"
                      rel="noopener noreferrer">Read the EULA <Icon name="external" /></a
                    >
                  </div>
                {:else}
                  <p class="muted">
                    Some games reserve related network ports as part of their server setup.
                  </p>
                {/if}
                {#if recipe.scope === 'factorio'}<p class="muted">
                    Installation checks a disposable world.
                  </p>{:else if recipe.scope === 'beammp'}<p class="muted">
                    New servers are private. To list the server, turn off Private in Settings.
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
                  <div class="field-grid">
                    <label class="field-cell"
                      ><span class="field-label">Instance ID</span><input
                        bind:value={draft.instanceKey}
                        oninput={() => {
                          if (draft) draft.identityCustomized = true;
                        }}
                        required
                      /></label
                    ><label class="field-cell"
                      ><span class="field-label">Install folder</span><input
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
    container: installer / inline-size;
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
  .wizard .muted {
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
    grid-template-areas:
      'back title next'
      'meta meta meta'
      'summary summary summary';
    align-items: stretch;
    gap: 0;
    margin-block-start: 0;
  }
  .status-message {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    min-width: 0;
    max-width: 100%;
    gap: var(--wizard-gap);
    color: var(--mod-positive-text);
    font-size: 0.8rem;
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
  .status-message.warning {
    color: var(--mod-warning-text);
  }
  .release-summary,
  .review-summary {
    display: flex;
    align-items: center;
    gap: var(--wizard-padding);
  }
  .release-summary > p,
  .review-summary > p {
    flex: 1;
    min-width: 0;
  }
  .review-summary {
    grid-area: summary;
    border-top: 1px solid var(--mod-border);
  }
  .installer,
  .wizard,
  .status-panel,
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
    grid-area: title;
    align-self: center;
    min-height: var(--control-height);
    padding: calc((var(--control-height) - var(--wizard-heading-line-height)) / 2) var(--wizard-gap);
    text-align: center;
  }
  .wizard-title h2 {
    line-height: max(1.15em, var(--wizard-heading-line-height));
  }
  .wizard-header .panel-actions {
    max-width: 100%;
    margin-inline: 0;
    border-inline-start: 0;
  }
  .wizard-header .wizard-back {
    grid-area: back;
    justify-self: start;
    border-inline-end: 1px solid var(--mod-border);
  }
  .wizard-header .wizard-next {
    grid-area: next;
    justify-self: end;
    border-inline-start: 1px solid var(--mod-border);
  }
  .wizard-header .panel-actions > button {
    gap: var(--wizard-unit);
    padding-inline: var(--wizard-gap);
  }
  .install {
    --install-accent: var(--mod-accent);
  }
  .install[data-scope='minecraft'] {
    --install-accent: #7ab749;
  }
  .install:is([data-scope='beammp'], [data-scope='factorio'], [data-scope='satisfactory']) {
    --install-accent: #f59b36;
  }
  .install:is([data-scope='gmod'], [data-scope='ets']) {
    --install-accent: #399de5;
  }
  .install:is([data-scope='sevendays'], [data-scope='ats']) {
    --install-accent: #e64d47;
  }
  .install[data-profile='undead_legacy'] {
    --install-accent: #51dcad;
  }
  .wizard-next button.primary.install {
    --action-border-color: color-mix(in srgb, var(--install-accent) 55%, transparent);
    position: relative;
    isolation: isolate;
    overflow: hidden;
    width: clamp(7.75rem, 100cqi - 12rem, 11.25rem);
    padding: var(--wizard-unit);
    background: color-mix(in srgb, var(--install-accent) 18%, black);
    color: var(--mod-control-foreground);
    font-size: 0.875rem;
  }
  .install-art {
    display: flex;
    pointer-events: none;
  }
  .install::after {
    content: '';
    position: absolute;
    inset: 0;
    background: linear-gradient(to top, #0006, transparent 60%);
    border-bottom: 2px solid var(--install-accent);
    pointer-events: none;
  }
  .install-label {
    position: relative;
    z-index: 1;
    display: inline-flex;
    flex: 1;
    justify-content: center;
    align-items: center;
    gap: var(--wizard-unit);
    text-shadow: 0 1px 3px black;
  }
  .install-label :global(.icon) {
    color: color-mix(in srgb, var(--install-accent) 35%, white);
    stroke-width: 2.2;
  }
  .install:is(:hover, :focus-visible):enabled {
    filter: brightness(1.15);
  }
  .install:disabled:not([aria-busy='true']) {
    filter: grayscale(0.85);
  }
  .install[aria-busy='true'] {
    opacity: 1;
  }
  .install[aria-busy='true'] .install-label {
    font-size: 0.75rem;
  }
  .install[aria-busy='true'] .install-label :global(.icon) {
    width: 16px;
    height: 16px;
  }
  .install[aria-busy='true']::after {
    --pitch: 20px;
    left: calc(-1 * var(--pitch));
    background: linear-gradient(-45deg, #0004 25%, #0006 25% 50%, #0004 50% 75%, #0006 75%);
    background-size: var(--pitch) var(--pitch);
  }
  @media (prefers-reduced-motion: no-preference) {
    .install-art {
      transition: transform var(--mod-motion-slow) var(--mod-motion-ease);
    }
    .install:is(:hover, :focus-visible):enabled .install-art {
      transform: scale(1.15);
    }
    .install:is(:hover, :focus-visible):enabled .install-label :global(.icon) {
      animation: download 640ms ease-in-out;
    }
    @keyframes download {
      38% {
        transform: translateY(-2px);
      }
      65% {
        transform: translateY(1px);
      }
    }
    .install:active:enabled .install-label {
      transform: translateY(1px);
    }
    .install[aria-busy='true']::after {
      animation: installing 800ms linear infinite;
    }
    @keyframes installing {
      to {
        transform: translateX(var(--pitch));
      }
    }
  }
  .wizard-header .wizard-meta {
    display: grid;
    grid-template-columns: minmax(0, 1fr) minmax(0, 2fr) minmax(0, 1fr);
    grid-area: meta;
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
  @media (width > 800px) {
    .step-fields:has(> :global(.latch)) {
      grid-template-columns: repeat(3, minmax(0, 1fr));
    }
  }
  .loader-status {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    background: var(--mod-card);
    color: var(--mod-muted);
    font-size: 0.8rem;
  }
  .loader-status p {
    flex: 1 1 10rem;
    padding: var(--wizard-padding);
  }
  .loader-status [role='alert'] {
    color: var(--mod-negative-text);
  }
  .loader-status button {
    flex: 1 0 auto;
    align-self: stretch;
    color: var(--mod-accent-text);
  }
  .step-fields {
    gap: 1px;
    background: var(--mod-border);
  }
  .field-cell :is(select, input) {
    height: var(--control-height);
    font-weight: 600;
    line-height: var(--wizard-line-height);
  }
  .field-cell option:disabled {
    color: var(--mod-muted);
  }
  .heap {
    --slider-borders: 0;
  }
  .heap > input {
    flex: 0 0 5rem;
    text-align: center;
    font-variant-numeric: tabular-nums;
  }
  .control-group > button {
    padding: 0;
    border: 0;
    color: var(--mod-muted);
    background: transparent;
  }
  .control-group > button:hover {
    color: var(--mod-accent-text);
    background: var(--mod-accent-wash);
  }
  .release-field-heading {
    align-items: center;
    justify-content: space-between;
  }
  .step-fields > :is(.release-summary, p),
  .review-summary {
    background: var(--mod-card);
    padding: var(--wizard-padding);
  }
  .field-help {
    display: grid;
    font-weight: 400;
    gap: var(--wizard-gap);
    padding: 0 var(--wizard-padding) var(--wizard-padding);
  }
  .field-help > button {
    justify-self: start;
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
  .choices > p {
    grid-column: 1 / -1;
    padding: var(--wizard-gap) var(--wizard-padding);
    border-bottom: 1px solid var(--mod-border);
  }
  .choices > button {
    border: 0;
    box-shadow: inset -1px -1px var(--mod-border);
    background: transparent;
  }
  .choices {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .choice {
    --focus-outline-offset: -2px;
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
  .minecraft .choice-label {
    padding-block: var(--wizard-gap);
  }
  .minecraft .choice-label .muted {
    font-weight: 500;
    text-wrap: balance;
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
  .node-choice :global(img) {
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
  .agreement > * {
    padding: var(--wizard-padding);
    background: var(--mod-card);
  }
  .agreement a {
    display: flex;
    align-items: center;
    justify-content: center;
    gap: var(--wizard-gap);
    font-weight: 600;
    --focus-outline-offset: -2px;
  }
  .agreement a:hover {
    background: var(--mod-accent-wash);
  }
  .agreement a,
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
  @media (max-width: 800px) {
    .minecraft .steps {
      display: grid;
      grid-template-columns: repeat(3, minmax(0, 1fr));
    }
    .step-fields > :global(.latch) {
      grid-column: 1 / -1;
    }
    .minecraft .steps li {
      justify-content: center;
      padding-inline: var(--wizard-unit);
    }
    .minecraft .steps li > span {
      width: auto;
    }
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
    dl {
      grid-template-columns: 1fr;
    }
    .minecraft dl > div {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: var(--wizard-unit) var(--wizard-gap);
      min-height: var(--control-height);
      padding: var(--wizard-gap) var(--wizard-padding);
    }
    .minecraft :is(dt, dd) {
      padding: 0;
      min-height: 0;
    }
  }
  @container installer (width < 31rem) {
    .wizard-header.review {
      grid-template-columns: auto minmax(0, 1fr) auto;
    }
    .review .wizard-next button.primary.install {
      font-size: 0.8125rem;
    }
    .install-detail {
      display: none;
    }
  }
  @container installer (width < 23rem) {
    .review .wizard-title {
      padding-inline: 0;
    }
    .review .wizard-title h2 {
      font-size: 0.875rem;
    }
  }
  @container installer (width < 18rem) {
    .wizard-header.review {
      grid-template-columns: auto minmax(0, 1fr);
      grid-template-areas:
        'title title'
        'back next'
        'meta meta'
        'summary summary';
    }
    .review-summary {
      flex-direction: column;
      align-items: start;
      gap: var(--wizard-gap);
    }
    .review-summary .wizard-status {
      align-self: end;
    }
    .review .muted,
    .review .status-message {
      line-height: 1.4;
    }
  }
  @media (max-width: 380px) {
    .minecraft .wizard-next button[type='submit'] :global(.icon) {
      display: none;
    }
  }
</style>
