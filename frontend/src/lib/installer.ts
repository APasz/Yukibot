import { branchKind, type ReleaseKind } from './releases';
import type { components } from '../generated/api';
import { installableLoaders } from '../generated/installable-loaders';
import defaults from '../generated/installer.json';
import type { PresetDirection } from './slider';

const PREFLIGHT_SECRET = 'preflight-secret';
export const MAX_PORT = defaults.maxPort;
export const minecraftHeapScale = { min: 1, max: 16, step: 1 } as const;
export type InstallableLoader = components['schemas']['MinecraftLoaderBuild']['loader'];
export type LoaderCatalog = components['schemas']['MinecraftLoaderCatalog'];
type MinecraftOptions = components['schemas']['MinecraftInstallOptions'];
export type JavaMajor = NonNullable<MinecraftOptions['java_major']>;
export type ServerSoftware = 'vanilla' | InstallableLoader;
export const softwareNames = defaults.minecraftLoaders;
const softwareOptions: readonly ServerSoftware[] = ['vanilla', ...installableLoaders];
const compareVersions = new Intl.Collator('en', { numeric: true }).compare;

export type InstallerConfiguration = components['schemas']['InstallerConfiguration'];
export type InstallAvailability = components['schemas']['InstallAvailability'];
export type InstallJob = components['schemas']['InstallJob'];
export type InstallCatalog = components['schemas']['NodeAppInstallCatalog'];
export type InstallRecipe = components['schemas']['NodeAppInstallRecipe'];
export type InstallRequest = components['schemas']['InstallRequest'];
export type InstallerCredentialNode = components['schemas']['InstallerCredentialNode'];
export type CredentialScope = components['schemas']['CredentialScope'];
export type CredentialSource = components['schemas']['NodeCredentialSource'];
type CredentialReference = NonNullable<InstallRequest['credential_source']>;
export type InstallProfile = components['schemas']['AppInstallProfile'];
export type InstallInputs = Partial<Record<components['schemas']['AppInstallInput'], string>>;
export type InstallerStep =
  'node' | 'app' | 'software' | 'release' | 'requirements' | 'server' | 'review';

export interface SoftwareChoice {
  id: ServerSoftware;
  releases: InstallRecipe['branches'];
}

function supportsLoader(
  branch: InstallRecipe['branches'][number] | undefined,
  id: InstallableLoader,
): boolean {
  return branch?.minecraft_loaders?.includes(id) ?? false;
}

export function softwareChoices(recipe: InstallRecipe): SoftwareChoice[] {
  if (recipe.scope !== 'minecraft') return [];
  const releases = [...recipe.branches].sort((a, b) => compareVersions(b.branch_id, a.branch_id));
  return softwareOptions
    .map((id) => ({
      id,
      releases:
        id === 'vanilla' ? releases : releases.filter((branch) => supportsLoader(branch, id)),
    }))
    .filter((choice) => choice.releases.length);
}

export function releaseKind(recipe: InstallRecipe, draft: InstallDraft): ReleaseKind | null {
  if (selectedProfile(recipe, draft.profile).steam_branch_id) return 'pinned';
  const branch = recipe.branches.find((branch) => branch.branch_id === draft.branch);
  return branch ? branchKind(branch) : null;
}

// Svelte number bindings yield null while an input is empty or incomplete.
type MinecraftDraft = Omit<MinecraftOptions, 'max_heap_gib' | 'rcon_port'> & {
  max_heap_gib: number | null;
  rcon_port: number | null;
};

export interface InstallDraft {
  instanceKey: string;
  friendlyName: string;
  subfolder: string;
  port: string;
  minecraft: MinecraftDraft | null;
  branch: string;
  profile: InstallProfile;
  archiveSource: string;
  inputs: InstallInputs;
  identityCustomized: boolean;
  publicListing: boolean;
  credentialKind: CredentialReference['kind'];
  authenticationSource: 'manual' | 'existing';
  credentialSource: Pick<CredentialReference, 'node_name' | 'app_name'> | null;
}

export const credentialLabels: Record<CredentialReference['kind'], string> = {
  beammp_auth_key: 'AuthKey',
  factorio_token: 'Token',
  factorio_password: 'Account password',
};

export const stepLabels: Record<InstallerStep, string> = {
  node: 'Node',
  app: 'Game',
  software: 'Software',
  release: 'Release',
  requirements: 'Requirements',
  server: 'Server',
  review: 'Review',
};

export const stepHeadings: Record<InstallerStep, string> = {
  ...stepLabels,
  node: 'Choose a node',
  app: 'Choose a game',
  software: 'Server software',
  review: 'Review install',
};

export function installerSteps(recipe: InstallRecipe | null): InstallerStep[] {
  return [
    'node',
    'app',
    ...(recipe?.scope === 'minecraft' ? ['software' as const] : []),
    'release',
    ...(recipe?.fields?.length ? ['requirements' as const] : []),
    'server',
    'review',
  ];
}

function defaultServerName(recipe: InstallRecipe, profile: InstallProfile = 'standard'): string {
  return profile === 'undead_legacy' ? '7D2D Undead Legacy' : recipe.label;
}

export function installDraft(recipe: InstallRecipe): InstallDraft {
  return {
    instanceKey: recipe.default_instance_key,
    friendlyName: defaultServerName(recipe),
    subfolder: recipe.default_subfolder,
    port: recipe.default_port === null ? '' : String(recipe.default_port),
    minecraft: recipe.scope === 'minecraft' ? { ...defaults.minecraft } : null,
    branch: recipe.default_branch_id ?? '',
    profile: 'standard',
    archiveSource: '',
    inputs: {},
    identityCustomized: false,
    publicListing: false,
    credentialKind: recipe.scope === 'beammp' ? 'beammp_auth_key' : 'factorio_token',
    authenticationSource: 'manual',
    credentialSource: null,
  };
}

function findProfile(recipe: InstallRecipe, value: string) {
  return recipe.profiles.find((option) => option.profile === value);
}

export function selectedProfile(
  recipe: InstallRecipe,
  value: string,
): InstallRecipe['profiles'][number] {
  const profile = findProfile(recipe, value);
  if (!profile) throw new Error('The selected installation profile is unavailable.');
  return profile;
}

export function refreshInstallDraft(recipe: InstallRecipe, draft: InstallDraft): InstallDraft {
  const profile = findProfile(recipe, draft.profile);
  if (!profile) draft = changeInstallProfile(recipe, draft, 'standard');
  const inputs: InstallInputs = {};
  for (const field of recipe.fields) inputs[field.key] = draft.inputs[field.key] ?? '';
  const selected = recipe.branches.find((item) => item.branch_id === draft.branch);
  const branch = profile?.steam_branch_id ?? selected?.branch_id ?? recipe.default_branch_id ?? '';
  const refreshed = {
    ...draft,
    inputs,
    branch,
    instanceKey: draft.identityCustomized ? draft.instanceKey : recipe.default_instance_key,
    subfolder: draft.identityCustomized ? draft.subfolder : recipe.default_subfolder,
  };
  if (refreshed.minecraft) {
    refreshed.minecraft = { ...refreshed.minecraft };
    const { mod_loader, java_major } = refreshed.minecraft;
    if (mod_loader && !supportsLoader(selected, mod_loader.loader))
      delete refreshed.minecraft.mod_loader;
    if (java_major && !selected?.java_versions?.includes(java_major))
      delete refreshed.minecraft.java_major;
  }
  return refreshed;
}

export function changeInstallProfile(
  recipe: InstallRecipe,
  draft: InstallDraft,
  value: string,
): InstallDraft {
  const selection = selectedProfile(recipe, value);
  const automaticName = draft.friendlyName === defaultServerName(recipe, draft.profile);
  return {
    ...draft,
    profile: selection.profile,
    branch: selection.steam_branch_id ?? recipe.default_branch_id ?? '',
    archiveSource: '',
    friendlyName: automaticName ? defaultServerName(recipe, selection.profile) : draft.friendlyName,
  };
}

export function credentialScope(
  recipe: InstallRecipe,
  draft: InstallDraft,
): CredentialScope | null {
  if (recipe.scope === 'beammp' || (recipe.scope === 'factorio' && draft.publicListing))
    return recipe.scope;
  return null;
}

export function validateRequirements(recipe: InstallRecipe, draft: InstallDraft): void {
  if (
    credentialScope(recipe, draft) &&
    draft.authenticationSource === 'existing' &&
    !draft.credentialSource
  )
    throw new Error(`Choose a ${recipe.label} instance with saved authentication.`);
  for (const field of installFields(recipe, draft)) {
    const value = installInputValue(field.key, draft.inputs[field.key]);
    if ((field.required || (recipe.scope === 'factorio' && draft.publicListing)) && !value)
      throw new Error(`${field.label} is required.`);
    if (field.key === 'beammp_auth_key') {
      if (value === PREFLIGHT_SECRET) throw new Error('Enter a BeamMP AuthKey.');
      if (/[\p{C}\p{Z}]/u.test(value))
        throw new Error(`${field.label} must not contain whitespace or control characters.`);
    }
    if (field.key === 'steam_game_server_login_token' && /\s/.test(value))
      throw new Error(`${field.label} must not contain whitespace.`);
  }
}

export function installInputValue(key: keyof InstallInputs, raw = ''): string {
  return key === 'factorio_password' ? raw : raw.trim();
}

export function installFields(recipe: InstallRecipe, draft: InstallDraft): InstallRecipe['fields'] {
  if (credentialScope(recipe, draft) && draft.authenticationSource === 'existing') return [];
  if (recipe.scope !== 'factorio') return recipe.fields;
  return draft.publicListing
    ? recipe.fields.filter(
        (field) => field.key === 'factorio_username' || field.key === draft.credentialKind,
      )
    : [];
}

export function changeFactorioAccess(draft: InstallDraft, publicListing: boolean): InstallDraft {
  return publicListing
    ? { ...draft, publicListing }
    : {
        ...draft,
        publicListing,
        inputs: clearCredentialInputs(draft.inputs, true),
        credentialSource: null,
        authenticationSource: 'manual',
      };
}

function clearCredentialInputs(values: InstallInputs, clearUsername: boolean): InstallInputs {
  const inputs = { ...values };
  if (clearUsername) delete inputs.factorio_username;
  delete inputs.beammp_auth_key;
  delete inputs.factorio_token;
  delete inputs.factorio_password;
  return inputs;
}

export function changeAuthenticationSource(
  draft: InstallDraft,
  source: InstallDraft['authenticationSource'],
): InstallDraft {
  return {
    ...draft,
    inputs: clearCredentialInputs(draft.inputs, true),
    credentialSource: null,
    authenticationSource: source,
    credentialKind:
      draft.credentialKind === 'beammp_auth_key' ? 'beammp_auth_key' : 'factorio_token',
  };
}

export function selectCredentialSource(
  draft: InstallDraft,
  nodeName: string,
  source: CredentialSource,
): InstallDraft {
  const beammp = draft.credentialKind === 'beammp_auth_key';
  const kind = beammp
    ? 'beammp_auth_key'
    : source.credential_kinds.includes('factorio_token')
      ? 'factorio_token'
      : 'factorio_password';
  if (
    source.unavailable_reason ||
    (!beammp && !source.username) ||
    !source.credential_kinds.includes(kind)
  )
    throw new Error('This instance has no usable saved authentication.');
  return {
    ...changeAuthenticationSource(draft, 'existing'),
    credentialSource: { node_name: nodeName, app_name: source.app_name },
    credentialKind: kind,
  };
}

export function changeFactorioCredential(
  draft: InstallDraft,
  credential: components['schemas']['FactorioCredentialKind'],
): InstallDraft {
  return {
    ...draft,
    credentialKind: credential,
    inputs: clearCredentialInputs(draft.inputs, false),
  };
}

function installPort(input: string | number | null, service: 'Game' | 'RCON'): number {
  const port = typeof input === 'string' ? Number(input) : input;
  if (
    port === null ||
    (typeof input === 'string' && !/^\d+$/.test(input)) ||
    !Number.isInteger(port) ||
    port < 1 ||
    port > MAX_PORT
  )
    throw new Error(`${service} port must be between 1 and ${MAX_PORT}.`);
  return port;
}

export function validMinecraftHeap(value: number | null): value is number {
  return value !== null && Number.isSafeInteger(value) && value >= minecraftHeapScale.min;
}

/** Step from the exact edit, not the browser's clamped range position. */
export function stepMinecraftHeap(value: number | null, direction: PresetDirection): number {
  const { min, step } = minecraftHeapScale;
  if (value === null || value < min) return min;
  const next = direction === 'higher' ? Math.floor(value) + step : Math.ceil(value) - step;
  return Number.isSafeInteger(next) ? Math.max(min, next) : value;
}

function minecraftOptions(
  draft: MinecraftDraft,
  branch: InstallRecipe['branches'][number] | undefined,
  gamePort: number | null,
): MinecraftOptions {
  const { accept_eula, max_heap_gib, mod_loader } = draft;
  const java = draft.java_major ?? branch?.java_versions?.[0];
  if (mod_loader && (!mod_loader.version || !supportsLoader(branch, mod_loader.loader)))
    throw new Error('Choose an available Minecraft loader build.');
  if (java && !branch?.java_versions?.includes(java))
    throw new Error('Select an available Java version.');
  const rcon_port = installPort(draft.rcon_port, 'RCON');
  if (rcon_port === gamePort) throw new Error('Game and RCON ports must be different.');
  if (!validMinecraftHeap(max_heap_gib))
    throw new Error('Enter a whole number of GiB for the Java heap.');
  if (!accept_eula) throw new Error('Accept the Minecraft EULA before installing.');
  return {
    accept_eula,
    max_heap_gib,
    rcon_port,
    ...(java && { java_major: java }),
    ...(mod_loader && { mod_loader: { ...mod_loader } }),
  };
}

export function installRequest(
  recipe: InstallRecipe,
  draft: InstallDraft,
  preflight = false,
): InstallRequest {
  validateRequirements(recipe, draft);
  const gamePort = draft.port.trim();
  const port = gamePort ? installPort(gamePort, 'Game') : null;
  const branch = recipe.branches.find((item) => item.branch_id === draft.branch);
  const minecraft =
    draft.minecraft && minecraftOptions(draft.minecraft, branch, port ?? recipe.default_port);
  if (![draft.instanceKey, draft.friendlyName, draft.subfolder].every((value) => value.trim()))
    throw new Error('Server name, instance ID and install folder are required.');
  const profile = selectedProfile(recipe, draft.profile);
  if (!profile.steam_branch_id && !branch) throw new Error('Choose an available release.');
  const inputs: InstallInputs = {};
  for (const field of installFields(recipe, draft)) {
    const value = installInputValue(field.key, draft.inputs[field.key]);
    if (value)
      inputs[field.key] = preflight && field.kind === 'password' ? PREFLIGHT_SECRET : value;
  }
  return {
    scope: recipe.scope,
    instance_key: draft.instanceKey.trim(),
    friendly_name: draft.friendlyName.trim(),
    subfolder: draft.subfolder.trim(),
    port,
    ...(minecraft && { minecraft }),
    branch_id: profile.steam_branch_id ?? draft.branch,
    public_listing: recipe.scope === 'factorio' && draft.publicListing,
    ...(credentialScope(recipe, draft) &&
    draft.authenticationSource === 'existing' &&
    draft.credentialSource
      ? {
          credential_source: {
            ...draft.credentialSource,
            kind: draft.credentialKind,
          },
        }
      : {}),
    inputs,
    profile: draft.profile,
    archive_source: draft.archiveSource.trim() || null,
  };
}

export function clearInstallSecrets(recipe: InstallRecipe, draft: InstallDraft): InstallDraft {
  const inputs = { ...draft.inputs };
  for (const field of recipe.fields) if (field.kind === 'password') delete inputs[field.key];
  return { ...draft, inputs };
}

export function releaseLabel(recipe: InstallRecipe, draft: InstallDraft): string {
  const profile = selectedProfile(recipe, draft.profile);
  return profile.steam_branch_id
    ? `7D2D ${profile.game_version} / ${profile.label} ${profile.overhaul_version}`
    : (recipe.branches.find((branch) => branch.branch_id === draft.branch)?.label ?? draft.branch);
}
