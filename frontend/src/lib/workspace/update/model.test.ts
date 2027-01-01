import { describe, expect, it } from 'vitest';
import {
  customError,
  installedValue,
  listedTarget,
  loaderCatalog,
  matches,
  proposedJava,
  releaseValue,
  savedTarget,
  updateCommand,
  verifyTarget,
  type Branch,
  type Info,
  type Review,
} from './model';

const stable: Branch = {
  branch_id: 'public',
  label: 'Stable',
  build_id: 15,
  password_required: false,
  password_saved: false,
  confirm_downgrade: false,
};
const beta = {
  ...stable,
  branch_id: 'beta',
  label: 'Experimental',
  build_id: 10,
  confirm_downgrade: true,
};
const steam: Info = {
  provider_kind: 'steamcmd',
  provider_label: 'SteamCMD',
  selected_branch_id: 'BETA',
  installed_branch_id: 'Public',
  installed_build_id: 12,
  installed_version: 'Steam public build 12',
  branches: [stable, beta],
  allows_custom_branch: true,
  custom_verify_available: false,
  recovery_required: false,
};
const review: Review = {
  action: 'update',
  revision: 'a'.repeat(64),
  saved: steam.selected_branch_id,
  target: listedTarget(beta),
};

describe('game update targets', () => {
  it('verifies the exact loader build even when previews are hidden', () => {
    const branch = { ...beta, branch_id: '0.20.2-beta', opt_in: true, confirm_downgrade: false };
    const info: Info = {
      ...steam,
      provider_kind: 'minecraft',
      minecraft: {
        game_version: '1.21.1',
        loader: 'fabric',
        max_heap_gib: 4,
        default_heap: false,
        java_major: 21,
        java_versions: [21, 25],
      },
      branches: [{ ...stable, branch_id: '0.20.1' }, branch],
      installed_branch_id: branch.branch_id,
    };
    expect(loaderCatalog(info)).toEqual({
      game_version: '1.21.1',
      loader: 'fabric',
      stable: ['0.20.1'],
      prereleases: [branch.branch_id],
    });
    expect(loaderCatalog(steam)).toBeUndefined();
    const settings = info.minecraft!;
    expect(proposedJava({ ...settings, java_major: 25 })).toBe(25);
    expect(proposedJava({ ...settings, java_major: 17 })).toBe(21);
    expect(proposedJava({ ...settings, java_major: null })).toBe(21);
    expect(proposedJava({ ...settings, java_versions: [] })).toBeUndefined();
    expect(verifyTarget(info)?.id).toBe(branch.branch_id);
    const repair: Review = { ...review, action: 'verify', target: listedTarget(branch) };
    expect(updateCommand(repair, false, '', 25)).toMatchObject({
      java_major: 25,
      action: 'verify',
      update_branch_id: branch.branch_id,
    });
    expect(updateCommand(review, true, '')).not.toHaveProperty('java_major');
    expect(matches(info, branch.branch_id, '0.20.2-BETA')).toBe(false);
    expect(verifyTarget({ ...info, installed_branch_id: '0.20.2-BETA' })).toBeUndefined();
  });

  it('distinguishes the saved update target from the installed verification target', () => {
    expect(savedTarget(steam)?.branch).toBe(beta);
    expect(verifyTarget(steam)?.branch).toBe(stable);
    expect(installedValue(steam)).toBe(12);
    expect(
      verifyTarget({ ...steam, branches: [{ ...stable, verify_blocked: 'Unavailable' }] }),
    ).toBeUndefined();
  });
  it('does not substitute another release or infer a custom installation', () => {
    const missing = { ...steam, branches: [], installed_branch_id: 'beta' };
    expect(savedTarget(missing)).toBeUndefined();
    expect(verifyTarget(missing)).toBeUndefined();
    const proven = { ...missing, custom_verify_available: true };
    expect(savedTarget(proven)).toEqual({ id: 'BETA', branch: null });
    expect(verifyTarget(proven)).toEqual(savedTarget(proven));
    expect(customError(steam, 'Public')).toMatch(/list/);
    expect(customError(steam, '-invalid')).toBeTruthy();
    expect(customError(steam, 'beta_2.4-internal')).toBeUndefined();
  });
  it('uses Factorio versions without treating a channel as a Steam build', () => {
    const channel = { ...stable, branch_id: 'stable', version: '2.0.4', build_id: null };
    const info: Info = {
      ...steam,
      provider_kind: 'factorio',
      provider_label: 'Factorio.com',
      branches: [channel],
      installed_version: '2.0.3',
      installed_build_id: null,
      installed_branch_id: 'stable',
      selected_branch_id: 'stable',
      allows_custom_branch: false,
    };
    expect(installedValue(info)).toBe('2.0.3');
    expect(releaseValue(verifyTarget(info)?.branch)).toBe('2.0.4');
  });
  it('requires consent for a downgrade or unlisted branch, including verification', () => {
    expect(() => updateCommand(review, false, '')).toThrow(/downgrade/);
    const hidden: Review = {
      ...review,
      action: 'verify',
      target: { id: 'internal', branch: null },
      saved: 'internal',
    };
    expect(() => updateCommand(hidden, false, '')).toThrow(/downgrade/);
    expect(updateCommand(hidden, true, '')).toEqual({
      revision: review.revision,
      action: 'verify',
      expected_branch_id: 'internal',
      update_branch_id: 'internal',
      custom_branch: true,
      confirm_downgrade: true,
    });
  });
  it('requires a missing password and omits empty credentials when a password is saved', () => {
    const locked = { ...stable, password_required: true };
    const target = { ...review, target: listedTarget(locked) };
    expect(() => updateCommand(target, false, '')).toThrow(/password/);
    expect(updateCommand(target, false, 'sample')).toEqual({
      revision: review.revision,
      action: 'update',
      expected_branch_id: 'BETA',
      update_branch_id: 'public',
      custom_branch: false,
      confirm_downgrade: false,
      beta_password: 'sample',
    });
    expect(
      updateCommand(
        { ...target, target: listedTarget({ ...locked, password_saved: true }) },
        false,
        '',
      ),
    ).not.toHaveProperty('beta_password');
  });
});
