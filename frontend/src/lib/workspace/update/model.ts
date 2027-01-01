import type { components } from '../../../generated/api';
import type { JavaMajor, LoaderCatalog } from '../../installer';

type Schemas = components['schemas'];
export type Catalogue = Schemas['UpdateCatalogue'];
export type Info = Catalogue['info'];
export type Branch = Info['branches'][number];
export type Attempt = NonNullable<Catalogue['attempt']>;
export type Command = Schemas['UpdateCommand'];

/** Only unlisted Steam targets lack publisher metadata. */
export type Target = Readonly<{ id: string; branch: Branch | null }>;
export type Review = { action: Command['action']; target: Target; revision: string; saved: string };

export const recoveryMessage =
  'Launch blocked after an incomplete installation. Run Update successfully to enable launch.';

export function proposedJava(minecraft: Info['minecraft']): JavaMajor | undefined {
  const versions = minecraft?.java_versions;
  const installed = minecraft?.java_major;
  return installed && versions?.includes(installed) ? installed : versions?.[0];
}

export function loaderCatalog(info: Info): LoaderCatalog | undefined {
  if (!info.minecraft) return;
  const { loader, game_version } = info.minecraft;
  const stable: string[] = [];
  const prereleases: string[] = [];
  for (const branch of info.branches) {
    (branch.opt_in ? prereleases : stable).push(branch.branch_id);
  }
  return { loader, game_version, stable, prereleases };
}

export function matches(info: Info, id: string, other?: string | null) {
  return info.provider_kind === 'minecraft'
    ? id === other
    : id.toLowerCase() === other?.toLowerCase();
}

function listed(info: Info, id?: string | null) {
  return info.branches.find((branch) => matches(info, branch.branch_id, id));
}

export function listedTarget(branch: Branch): Target {
  return { id: branch.branch_id, branch };
}

export function savedTarget(info: Info): Target | undefined {
  const saved = listed(info, info.selected_branch_id);
  if (saved) return listedTarget(saved);
  if (info.custom_verify_available) return { id: info.selected_branch_id, branch: null };
}

export function verifyTarget(info: Info): Target | undefined {
  if (info.custom_verify_available) return savedTarget(info);
  const installed = listed(info, info.installed_branch_id);
  if (installed && !installed.verify_blocked) return listedTarget(installed);
}

export function customError(info: Info, id: string) {
  if (!id) return 'Enter an unlisted Steam branch.';
  if (listed(info, id)) return 'Select this branch from the list above.';
  if (!/^[a-zA-Z0-9_][a-zA-Z0-9_.-]*$/.test(id))
    return 'Use letters, numbers, underscores, dots or hyphens. Start with a letter, number or underscore.';
}

export function releaseValue(branch?: Branch | null) {
  return branch?.build_id ?? branch?.version;
}

export function installedValue(info: Info) {
  return info.installed_build_id ?? info.installed_version;
}

export function releaseLabel(value?: string | number | null) {
  return typeof value === 'number' ? `Build ${value}` : (value ?? 'Unknown');
}

export function requiresConsent(target: Target) {
  return target.branch?.confirm_downgrade ?? true;
}

export function requiresPassword({ branch }: Target) {
  return !!branch?.password_required && !branch.password_saved;
}

export function updateCommand(
  review: Review,
  consent: boolean,
  password: string,
  java?: JavaMajor,
): Command {
  const { action, target, saved, revision } = review;
  const downgrade = requiresConsent(target);
  if (downgrade && !consent) throw new Error('Confirm the possible downgrade first.');
  if (requiresPassword(target) && !password) throw new Error('Enter the beta password.');
  return {
    action,
    revision,
    expected_branch_id: saved,
    update_branch_id: target.id,
    custom_branch: !target.branch,
    confirm_downgrade: downgrade && consent,
    ...(java && { java_major: java }),
    ...(password && { beta_password: password }),
  };
}

export function operationLabel(action: Attempt['operation_kind']) {
  return action === 'verify' ? 'Verify / repair' : 'Update';
}

export function attemptLabel(attempt: Attempt) {
  return `${operationLabel(attempt.operation_kind)} ${attempt.state === 'running' ? 'in progress' : attempt.state}`;
}

const dateFormat = new Intl.DateTimeFormat(undefined, { dateStyle: 'short', timeStyle: 'short' });
export function timestamp(ms: number) {
  return dateFormat.format(ms);
}
