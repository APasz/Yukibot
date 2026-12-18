import type { components } from '../generated/api';

export type InstallerConfiguration = components['schemas']['InstallerConfiguration'];
export type InstallAvailability = components['schemas']['InstallAvailability'];
export type InstallJob = components['schemas']['InstallJob'];
export type InstallCatalog = components['schemas']['NodeAppInstallCatalog'];
export type InstallRecipe = components['schemas']['NodeAppInstallRecipe'];
export type InstallRequest = components['schemas']['InstallRequest'];
export type FactorioCredentialNode = components['schemas']['FactorioCredentialNode'];
export type FactorioCredentialSource = components['schemas']['NodeFactorioCredentialSource'];
type FactorioCredentialReference = NonNullable<InstallRequest['factorio_credential_source']>;
export type InstallProfile = components['schemas']['AppInstallProfile'];
export type InstallInputs = Partial<Record<components['schemas']['AppInstallInput'], string>>;
export type InstallerStep = 'node' | 'app' | 'release' | 'requirements' | 'server' | 'review';
export type ReleaseKind = 'stable' | 'experimental' | 'pinned' | 'named';
type InstallBranch = InstallRecipe['branches'][number];

export function installBranchKind(branch: InstallBranch): ReleaseKind {
  const id = branch.branch_id.toLowerCase();
  if (id === 'public' || /^(?:latest[_-])?stable$/.test(id)) return 'stable';
  if (/^(?:temporary_|version_)?(?:v|a|alpha)?\d+(?:[._]\d+)+(?:[._-].*)?$/.test(id))
    return 'pinned';
  if (/(?:^|[\s_-])(experimental|beta|unstable|preview)(?:$|[\s_-])/i.test(`${id} ${branch.label}`))
    return 'experimental';
  return 'named';
}

export function installBranches(recipe: InstallRecipe): InstallBranch[] {
  const stable: InstallBranch[] = [];
  const experimental: InstallBranch[] = [];
  const other: InstallBranch[] = [];
  for (const branch of recipe.branches) {
    const kind = installBranchKind(branch);
    if (kind === 'stable') stable.push(branch);
    else if (kind === 'experimental') experimental.push(branch);
    else other.push(branch);
  }
  return [...stable, ...experimental, ...other];
}

export function releaseKind(recipe: InstallRecipe, draft: InstallDraft): ReleaseKind | null {
  if (selectedProfile(recipe, draft).steam_branch_id) return 'pinned';
  const branch = recipe.branches.find((branch) => branch.branch_id === draft.branch);
  return branch ? installBranchKind(branch) : null;
}

export interface InstallDraft {
  instanceKey: string;
  friendlyName: string;
  subfolder: string;
  port: string;
  branch: string;
  profile: InstallProfile;
  archiveSource: string;
  inputs: InstallInputs;
  identityCustomized: boolean;
  publicListing: boolean;
  factorioCredential: FactorioCredentialReference['kind'];
  factorioAuthenticationSource: 'manual' | 'existing';
  factorioCredentialSource: Pick<FactorioCredentialReference, 'node_name' | 'app_name'> | null;
}

export const stepLabels: Record<InstallerStep, string> = {
  node: 'Node',
  app: 'Game',
  release: 'Release',
  requirements: 'Requirements',
  server: 'Server',
  review: 'Review',
};

export function installerSteps(recipe: InstallRecipe | null): InstallerStep[] {
  return [
    'node',
    'app',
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
    branch: recipe.default_branch_id,
    profile: 'standard',
    archiveSource: '',
    inputs: {},
    identityCustomized: false,
    publicListing: false,
    factorioCredential: 'factorio_token',
    factorioAuthenticationSource: 'manual',
    factorioCredentialSource: null,
  };
}

export function selectedProfile(
  recipe: InstallRecipe,
  draft: InstallDraft,
): InstallRecipe['profiles'][number] {
  const profile = recipe.profiles.find((profile) => profile.profile === draft.profile);
  if (!profile) throw new Error('The selected installation profile is unavailable.');
  return profile;
}

export function refreshInstallDraft(recipe: InstallRecipe, draft: InstallDraft): InstallDraft {
  const profile = recipe.profiles.find((profile) => profile.profile === draft.profile);
  if (!profile) draft = changeInstallProfile(recipe, draft, 'standard');
  const inputs: InstallInputs = {};
  for (const field of recipe.fields) inputs[field.key] = draft.inputs[field.key] ?? '';
  return {
    ...draft,
    inputs,
    profile: profile?.profile ?? 'standard',
    archiveSource: profile ? draft.archiveSource : '',
    branch:
      profile?.steam_branch_id ??
      (recipe.branches.some((branch) => branch.branch_id === draft.branch)
        ? draft.branch
        : recipe.default_branch_id),
    instanceKey: draft.identityCustomized ? draft.instanceKey : recipe.default_instance_key,
    subfolder: draft.identityCustomized ? draft.subfolder : recipe.default_subfolder,
  };
}

export function changeInstallProfile(
  recipe: InstallRecipe,
  draft: InstallDraft,
  profile: InstallProfile,
): InstallDraft {
  const selection = selectedProfile(recipe, { ...draft, profile });
  const automaticName = draft.friendlyName === defaultServerName(recipe, draft.profile);
  return {
    ...draft,
    profile,
    branch: selection.steam_branch_id ?? recipe.default_branch_id,
    archiveSource: '',
    friendlyName: automaticName ? defaultServerName(recipe, profile) : draft.friendlyName,
  };
}

export function validateRequirements(recipe: InstallRecipe, draft: InstallDraft): void {
  if (
    recipe.scope === 'factorio' &&
    draft.publicListing &&
    draft.factorioAuthenticationSource === 'existing' &&
    !draft.factorioCredentialSource
  )
    throw new Error('Choose a Factorio instance with saved authentication.');
  for (const field of installFields(recipe, draft)) {
    const value = installInputValue(field.key, draft.inputs[field.key]);
    if ((field.required || (recipe.scope === 'factorio' && draft.publicListing)) && !value)
      throw new Error(`${field.label} is required.`);
    if (field.key === 'steam_game_server_login_token' && /\s/.test(value))
      throw new Error(`${field.label} must not contain whitespace.`);
  }
}

export function installInputValue(key: keyof InstallInputs, raw = ''): string {
  return key === 'factorio_password' ? raw : raw.trim();
}

export function installFields(recipe: InstallRecipe, draft: InstallDraft): InstallRecipe['fields'] {
  if (recipe.scope !== 'factorio') return recipe.fields;
  return draft.publicListing && draft.factorioAuthenticationSource === 'manual'
    ? recipe.fields.filter(
        (field) => field.key === 'factorio_username' || field.key === draft.factorioCredential,
      )
    : [];
}

export function changeFactorioAccess(draft: InstallDraft, publicListing: boolean): InstallDraft {
  return publicListing
    ? { ...draft, publicListing }
    : {
        ...draft,
        publicListing,
        inputs: clearFactorioInputs(draft.inputs, true),
        factorioCredentialSource: null,
        factorioAuthenticationSource: 'manual',
      };
}

function clearFactorioInputs(values: InstallInputs, clearUsername: boolean): InstallInputs {
  const inputs = { ...values };
  if (clearUsername) delete inputs.factorio_username;
  delete inputs.factorio_token;
  delete inputs.factorio_password;
  return inputs;
}

export function changeFactorioAuthenticationSource(
  draft: InstallDraft,
  source: InstallDraft['factorioAuthenticationSource'],
): InstallDraft {
  return {
    ...draft,
    inputs: clearFactorioInputs(draft.inputs, true),
    factorioCredentialSource: null,
    factorioAuthenticationSource: source,
    factorioCredential: 'factorio_token',
  };
}

export function selectFactorioCredentialSource(
  draft: InstallDraft,
  nodeName: string,
  source: FactorioCredentialSource,
): InstallDraft {
  if (source.unavailable_reason || !source.username || !source.credential_kinds.length)
    throw new Error('This Factorio instance has no usable saved authentication.');
  return {
    ...changeFactorioAuthenticationSource(draft, 'existing'),
    factorioCredentialSource: { node_name: nodeName, app_name: source.app_name },
    factorioCredential: source.credential_kinds.includes('factorio_token')
      ? 'factorio_token'
      : 'factorio_password',
  };
}

export function changeFactorioCredential(
  draft: InstallDraft,
  credential: InstallDraft['factorioCredential'],
): InstallDraft {
  return {
    ...draft,
    factorioCredential: credential,
    inputs: clearFactorioInputs(draft.inputs, false),
  };
}

export function installRequest(
  recipe: InstallRecipe,
  draft: InstallDraft,
  preflight = false,
): InstallRequest {
  validateRequirements(recipe, draft);
  const port = draft.port.trim();
  if (port && (!/^[0-9]+$/.test(port) || Number(port) < 1 || Number(port) > 65535))
    throw new Error('Game port must be between 1 and 65535.');
  if (![draft.instanceKey, draft.friendlyName, draft.subfolder].every((value) => value.trim()))
    throw new Error('Server name, instance ID and install folder are required.');
  const profile = selectedProfile(recipe, draft);
  if (
    !profile.steam_branch_id &&
    !recipe.branches.some((branch) => branch.branch_id === draft.branch)
  )
    throw new Error('Choose an available release.');
  const inputs: InstallInputs = {};
  for (const field of installFields(recipe, draft)) {
    const value = installInputValue(field.key, draft.inputs[field.key]);
    if (value)
      inputs[field.key] = preflight && field.kind === 'password' ? 'preflight-secret' : value;
  }
  return {
    scope: recipe.scope,
    instance_key: draft.instanceKey.trim(),
    friendly_name: draft.friendlyName.trim(),
    subfolder: draft.subfolder.trim(),
    port: port ? Number(port) : null,
    branch_id: profile.steam_branch_id ?? draft.branch,
    public_listing: recipe.scope === 'factorio' && draft.publicListing,
    ...(recipe.scope === 'factorio' &&
    draft.publicListing &&
    draft.factorioAuthenticationSource === 'existing' &&
    draft.factorioCredentialSource
      ? {
          factorio_credential_source: {
            ...draft.factorioCredentialSource,
            kind: draft.factorioCredential,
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
  const profile = selectedProfile(recipe, draft);
  return profile.steam_branch_id
    ? `7D2D ${profile.game_version} / ${profile.label} ${profile.overhaul_version}`
    : (recipe.branches.find((branch) => branch.branch_id === draft.branch)?.label ?? draft.branch);
}
