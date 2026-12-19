import type { components } from '../generated/api';
import { aliasDraft, type AliasConfiguration, type AliasDraft, type AliasNotice } from './aliases';
import type {
  InstallAvailability,
  InstallJob,
  InstallRecipe,
  InstallerConfiguration,
  InstallerStep,
} from './installer';
import type { Mirror, MirrorConfiguration, MirrorPanel, MirrorSetup } from './mirrors';
import type { MessageInput } from './notifications';
import type { Configuration, Identity } from './types';

type Schemas = components['schemas'];
export type PreviewPage = keyof PreviewStates;
export interface NetworkPreview {
  configuration: Configuration;
  error: string;
  needsLogin?: boolean;
}
export interface AliasesPreview {
  configuration: AliasConfiguration;
  draft: AliasDraft;
  notice?: AliasNotice;
  notification?: MessageInput;
  needsLogin?: boolean;
}
export interface MirrorsPreview {
  configuration: MirrorConfiguration;
  notification?: MessageInput;
  configurationError?: string;
  needsLogin?: boolean;
  panel?: MirrorPanel;
  panelError?: string;
  setup?: MirrorSetup;
}
export interface InstallerPreview {
  configuration: InstallerConfiguration;
  availability?: InstallAvailability;
  error?: string;
  availabilityError?: string;
  releaseError?: string;
  statusError?: { message: string; retryable: boolean };
  accessError?: 'expired' | 'forbidden';
  recipe?: InstallRecipe;
  step?: InstallerStep;
  job?: InstallJob;
}
export interface SigninPreview {
  configuration: Schemas['SignInConfiguration'];
  configurationError?: boolean;
  failureDetail?: string;
}
export interface AboutPreview {
  configuration: Schemas['AboutConfiguration'];
  error: string;
}

interface PreviewStates {
  network: NetworkPreview;
  aliases: AliasesPreview;
  mirrors: MirrorsPreview;
  installer: InstallerPreview;
  signin: SigninPreview;
  about: AboutPreview;
}
export type NoticeScenario = {
  [P in PreviewPage]: {
    id: string;
    page: P;
    label: string;
    description: string;
    state: PreviewStates[P];
  };
}[PreviewPage];

export function previewFeedback(scenario: NoticeScenario): 'inline' | 'toast' | 'signin' {
  switch (scenario.page) {
    case 'network':
      return scenario.state.needsLogin ? 'signin' : 'toast';
    case 'aliases':
      return scenario.state.needsLogin
        ? 'signin'
        : scenario.state.notification || scenario.state.draft.syncPending
          ? 'toast'
          : 'inline';
    case 'mirrors':
      return scenario.state.needsLogin
        ? 'signin'
        : scenario.state.notification || scenario.state.configurationError
          ? 'toast'
          : 'inline';
    case 'installer':
      return scenario.state.accessError === 'expired'
        ? 'signin'
        : scenario.state.releaseError ||
            scenario.state.availabilityError ||
            scenario.state.statusError
          ? 'toast'
          : 'inline';
    case 'signin':
      return scenario.state.configurationError || scenario.state.failureDetail ? 'toast' : 'inline';
    case 'about':
      return 'toast';
  }
}

export function redirectedSigninPreview(page: PreviewPage): SigninPreview {
  const paths: Readonly<Record<PreviewPage, string>> = {
    network: '/mod-web/network',
    aliases: '/aliases',
    mirrors: '/mod-web/mirrors',
    installer: '/mod-web/app-installer',
    signin: '/auth/signin',
    about: '/auth/about',
  };
  return { configuration: { ...signin, next_path: paths[page] } };
}

export const previewPageLabels: Readonly<Record<PreviewPage, string>> = {
  network: 'Network',
  aliases: 'Aliases',
  mirrors: 'Mirrors',
  installer: 'App Installer',
  signin: 'Sign-in',
  about: 'About',
};

const identity: Identity = {
  user_id: 'notice-preview',
  display_name: 'Preview user',
  is_admin: true,
  pinned_utilities: [],
  pinned_utilities_icon_only: false,
  tooltip_above_on_touch_device: true,
  css_variables: {},
  level_label: 'Sudo',
  level_tone: 'purple',
  utilities: [],
};
const network: Configuration = {
  identity,
  targets: [{ id: 'yuki', label: 'Yuki', kind: 'node', url: '/api/probe/yuki' }],
  bandwidth_target_ids: ['yuki'],
  limits: {
    interval_ms: 2000,
    timeout_ms: 5000,
    context_interval_ms: 10000,
    max_duration_ms: 1800000,
    max_targets: 16,
    retention_days: 7,
  },
  bandwidth_limits: {
    idle_duration_ms: 3000,
    transfer_duration_ms: 5000,
    probe_interval_ms: 500,
    max_bytes_per_direction: 33554432,
    max_request_bytes: 2097152,
    parallel_requests: 4,
    max_tests_per_recording: 5,
  },
  bandwidth_sizes: [33554432],
  bandwidth_durations: [5000],
};
const aliases: AliasConfiguration = {
  identity,
  can_manage_users: true,
  users: [{ user_id: identity.user_id, label: identity.display_name }],
  scopes: [{ key: 'minecraft', label: 'Minecraft' }],
};
const aliasProfile: AliasDraft['profile'] = {
  user_id: identity.user_id,
  label: identity.display_name,
  is_manual: false,
  revision: null,
  values: {
    display_name: 'Preview user',
    general_aliases: ['Preview'],
    app_aliases: { minecraft: 'PreviewPlayer' },
    steam_id: '',
    minecraft_uuid: '',
  },
};
const mirror: Mirror = {
  project_id: 'preview-program',
  display_name: 'ComputerCraft program',
  owner_user_id: identity.user_id,
  source: { host: 'github', repository: 'example/program', tracking_mode: 'branch', ref: 'main' },
  publish_root: '',
  sync_state: 'published',
  status_detail: null,
  published_revision: 'abc1234',
  published_at: '2026-12-17T00:00:00Z',
  last_checked_at: '2026-12-17T00:00:00Z',
  next_check_at: null,
  base_url: '/mirrors/preview-program',
  snapshot_available: true,
};
const mirrors: MirrorConfiguration = { identity, archive_max_bytes: 10485760, projects: [mirror] };
const mirrorSetup: MirrorSetup = {
  has_startup: false,
  automatic_command: '',
  manual_command: 'wget run https://example.invalid/preview/install.lua',
  startup_snippet: '',
  state_root: '/preview-program',
};
const installer: InstallerConfiguration = {
  identity,
  nodes: [{ node_name: 'yuki', label: 'Yuki' }],
  availability: { blocked: false, recovering: false },
};
const recipe: InstallRecipe = {
  scope: 'minecraft',
  label: 'Minecraft',
  default_port: 25565,
  default_branch_id: 'stable',
  default_instance_key: 'preview',
  default_subfolder: 'minecraft-preview',
  branches: [{ branch_id: 'stable', label: 'Stable' }],
  profiles: [{ profile: 'standard', label: 'Standard' }],
  fields: [],
};
const signin: Schemas['SignInConfiguration'] = {
  mode: 'discord',
  next_path: '/',
  show_api_actions: false,
  development_levels: [],
  administrator_groups: [],
  information_links: [],
};
const expiredSession = 'Your session has expired. Sign in again to continue.';
const serverError = 'The server returned HTTP 503. Please try again.';

export const noticeScenarios: readonly NoticeScenario[] = [
  {
    id: 'network-session',
    page: 'network',
    label: 'Session expired',
    description:
      'An expired recording session redirects to sign-in, preserving the return URL and recording draft.',
    state: { configuration: network, error: expiredSession, needsLogin: true },
  },
  {
    id: 'network-reports',
    page: 'network',
    label: 'Reports unavailable',
    description: 'The workspace loaded, but fetching saved sessions failed.',
    state: { configuration: network, error: serverError },
  },
  {
    id: 'aliases-conflict',
    page: 'aliases',
    label: 'Conflicting draft',
    description: 'A newer saved profile conflicts with the draft being edited.',
    state: {
      configuration: aliases,
      draft: { ...aliasDraft(aliasProfile), conflicted: true },
      notice: { tone: 'warning', text: 'This draft conflicts with a newer saved profile.' },
    },
  },
  {
    id: 'aliases-sync',
    page: 'aliases',
    label: 'Sync pending',
    description:
      'A persistent toast offers Retry while locally saved aliases await synchronization.',
    state: {
      configuration: aliases,
      draft: { ...aliasDraft(aliasProfile), syncPending: true },
      notice: {
        tone: 'warning',
        text: 'Changes saved locally. Remote sync is pending.',
      },
    },
  },
  {
    id: 'aliases-validation',
    page: 'aliases',
    label: 'Validation error',
    description: 'The form contains a duplicate general alias.',
    state: {
      configuration: aliases,
      draft: { ...aliasDraft(aliasProfile), newAlias: 'Preview' },
      notice: { tone: 'error', text: 'That general alias is already in this draft.' },
    },
  },
  {
    id: 'aliases-fallback',
    page: 'aliases',
    label: 'Requested user unavailable',
    description: 'A toast explains why the requested user was replaced with your own profile.',
    state: {
      configuration: aliases,
      draft: aliasDraft(aliasProfile),
      notification: {
        tone: 'warning',
        message: 'The requested user is unavailable. Showing your profile.',
      },
    },
  },
  {
    id: 'mirrors-saved',
    page: 'mirrors',
    label: 'Mirror published',
    description: 'A successful publish is confirmed with a bottom-centre toast.',
    state: {
      configuration: mirrors,
      notification: { tone: 'positive', message: 'Mirror published.' },
    },
  },
  {
    id: 'mirrors-copy',
    page: 'mirrors',
    label: 'Command copied',
    description: 'Copy confirmation appears as a toast above the installation instructions dialog.',
    state: {
      configuration: mirrors,
      panel: { kind: 'setup', project: mirror },
      setup: mirrorSetup,
      notification: { tone: 'positive', message: 'Copied.' },
    },
  },
  {
    id: 'mirrors-setup',
    page: 'mirrors',
    label: 'Manual startup required',
    description: 'Installation instructions explain that this program needs manual startup.',
    state: {
      configuration: mirrors,
      panel: { kind: 'setup', project: mirror },
      setup: mirrorSetup,
    },
  },
  {
    id: 'mirrors-error',
    page: 'mirrors',
    label: 'Status unavailable',
    description:
      'A persistent Retry toast keeps previously loaded mirrors visible when status refresh fails.',
    state: { configuration: mirrors, configurationError: serverError },
  },
  {
    id: 'installer-blocked',
    page: 'installer',
    label: 'Another install active',
    description: 'Another installation holds the install slot; setup is hidden until it finishes.',
    state: {
      configuration: installer,
      availability: { blocked: true, recovering: false, operation_url: '/mod-web/operations' },
    },
  },
  {
    id: 'installer-recovering',
    page: 'installer',
    label: 'Reconciling install state',
    description:
      'Setup stays hidden while the portal waits for nodes to reconcile installation state.',
    state: { configuration: installer, availability: { blocked: true, recovering: true } },
  },
  {
    id: 'installer-release',
    page: 'installer',
    label: 'Cached releases',
    description: 'The release step keeps cached choices after a refresh fails.',
    state: { configuration: installer, recipe, step: 'release', releaseError: serverError },
  },
  {
    id: 'installer-availability',
    page: 'installer',
    label: 'Availability check failed',
    description: 'Install availability cannot be checked while configuring the server.',
    state: { configuration: installer, availabilityError: serverError },
  },
  {
    id: 'installer-session',
    page: 'installer',
    label: 'Session expired',
    description: 'An expired installer session redirects to sign-in with its return URL.',
    state: { configuration: installer, error: expiredSession, accessError: 'expired' },
  },
  {
    id: 'installer-progress',
    page: 'installer',
    label: 'Progress disconnected',
    description: 'An active job remains visible while progress monitoring reconnects.',
    state: {
      configuration: installer,
      statusError: { message: serverError, retryable: true },
      job: {
        running: true,
        operation_url: '/mod-web/operations',
        status: {
          job_id: 'preview-job',
          node: 'yuki',
          scope: 'minecraft',
          profile: 'standard',
          state: 'installing',
          summary: 'Downloading server files',
          progress_percent: 42,
          log_lines: ['Downloading server files…'],
        },
      },
    },
  },
  {
    id: 'signin-oauth',
    page: 'signin',
    label: 'Discord sign-in failed',
    description: 'A persistent toast shows Discord sign-in failure details and a Retry action.',
    state: { configuration: signin, failureDetail: 'Discord sign-in was cancelled.' },
  },
  {
    id: 'signin-config',
    page: 'signin',
    label: 'Sign-in options unavailable',
    description: 'The sign-in panel offers a retry when its options cannot be loaded.',
    state: { configuration: signin, configurationError: true },
  },
  {
    id: 'signin-setup',
    page: 'signin',
    label: 'OAuth setup required',
    description: 'Discord OAuth has not been configured for this portal.',
    state: {
      configuration: {
        ...signin,
        mode: 'unavailable',
        callback_url: 'https://portal.example/auth/discord/callback',
      },
    },
  },
  {
    id: 'about-error',
    page: 'about',
    label: 'Refresh failed',
    description: 'About keeps previously loaded information while offering a retry.',
    state: {
      configuration: {
        identity,
        supported_apps: [
          { scope: 'minecraft', label: 'Minecraft', install_profile: 'standard' },
          { scope: 'factorio', label: 'Factorio', install_profile: 'standard' },
          { scope: 'sevendays', label: '7 Days to Die', install_profile: 'standard' },
          { scope: 'sevendays', label: 'Undead Legacy', install_profile: 'undead_legacy' },
        ],
        repository_url: 'https://github.com/APasz/Yukibot',
      },
      error: serverError,
    },
  },
];

export function findNoticeScenario(id: string): NoticeScenario {
  const scenario = noticeScenarios.find((scenario) => scenario.id === id);
  if (!scenario) throw new Error(`Unknown inline notice preview: ${id}`);
  return scenario;
}

/** Keep all preview requests in memory, including requests made by page actions. */
export function previewResponse(request: Request): Response {
  const path = new URL(request.url).pathname;
  if (request.method === 'GET') {
    switch (path) {
      case '/api/network/config':
        return Response.json(network);
      case '/api/network/apps':
        return Response.json({
          apps: [],
          unavailable_nodes: [],
        } satisfies Schemas['NetworkAppList']);
      case '/api/network/reports':
        return Response.json({ reports: [] } satisfies Schemas['NetworkReportList']);
      case '/api/aliases/config':
        return Response.json(aliases);
      case `/api/aliases/users/${identity.user_id}`:
        return Response.json(aliasProfile);
      case '/api/mirrors/config':
        return Response.json(mirrors);
      case `/api/mirrors/projects/${mirror.project_id}/setup`:
        return Response.json(mirrorSetup);
      case '/api/app-installer/config':
        return Response.json(installer);
      case '/api/app-installer/availability':
        return Response.json(installer.availability);
      case '/api/app-installer/nodes/yuki/catalog':
        return Response.json({
          node: 'yuki',
          recipes: [recipe],
        } satisfies Schemas['NodeAppInstallCatalog']);
      case '/api/signin/config':
        return Response.json(signin);
      case '/api/signin/nodes':
        return Response.json([] satisfies Schemas['SignInNode'][]);
      case '/api/about/config':
        return Response.json(findNoticeScenario('about-error').state.configuration);
    }
  }
  return Response.json(
    { detail: 'This is a visual preview. Reset the preview to restore the sample state.' },
    { status: 409 },
  );
}
