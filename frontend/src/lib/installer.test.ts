import { describe, expect, it } from 'vitest';
import {
  changeInstallProfile,
  clearInstallSecrets,
  installDraft,
  installBranches,
  installBranchKind,
  installerSteps,
  installRequest,
  refreshInstallDraft,
  releaseKind,
  type InstallRecipe,
} from './installer';

export const recipe: InstallRecipe = {
  scope: 'sevendays',
  label: '7 Days to Die',
  default_port: 26900,
  default_branch_id: 'public',
  default_instance_key: 'beta',
  default_subfolder: 'sevendays-beta',
  branches: [{ branch_id: 'public', label: 'Stable' }],
  fields: [
    { key: 'steam_game_server_login_token', label: 'GSLT', kind: 'password', required: true },
  ],
  profiles: [
    { profile: 'standard', label: 'Vanilla' },
    {
      profile: 'undead_legacy',
      label: 'Undead Legacy',
      steam_branch_id: 'v2.6',
      game_version: '2.6',
      overhaul_version: '2.7.40',
    },
  ],
};

describe('installer drafts', () => {
  it.each(['sevendays', 'ets', 'ats'])(
    'keeps stable and beta channels before versions for %s',
    (scope) => {
      const experimentalBranchId = scope === 'sevendays' ? 'latest_experimental' : 'public_beta';
      const branches = [
        { branch_id: 'v3.5', label: 'Version 3.5 Stable' },
        { branch_id: 'public', label: 'Stable' },
        { branch_id: 'temporary_1_56', label: 'Version 1.56' },
        {
          branch_id: experimentalBranchId,
          label: 'Experimental / Public Beta',
        },
        { branch_id: 'v2.6', label: 'Version 2.6 Stable' },
      ];
      expect(
        installBranches({ ...recipe, scope, branches }).map((branch) => branch.branch_id),
      ).toEqual(['public', experimentalBranchId, 'v3.5', 'temporary_1_56', 'v2.6']);
      expect(branches[0]?.branch_id).toBe('v3.5');
    },
  );

  it.each([
    ['public', 'Stable', 'stable'],
    ['latest_experimental', 'Experimental', 'experimental'],
    ['public_beta', 'Public Beta', 'experimental'],
    ['experimental', 'Experimental', 'experimental'],
    ['v3.5', 'Version 3.5 Stable', 'pinned'],
    ['v1.4', 'Version 1.4 Experimental', 'pinned'],
    ['alpha21.2', 'Alpha 21.2', 'pinned'],
    ['temporary_1_56', 'Temporary 1.56', 'pinned'],
    ['x86-64', 'Chromium', 'named'],
  ] as const)('classifies %s (%s) as %s', (branch_id, label, kind) => {
    expect(installBranchKind({ branch_id, label })).toBe(kind);
  });

  it('marks overhaul versions as pinned and leaves an unavailable selection unclassified', () => {
    const draft = installDraft(recipe);
    expect(releaseKind(recipe, draft)).toBe('stable');
    expect(releaseKind(recipe, changeInstallProfile(recipe, draft, 'undead_legacy'))).toBe(
      'pinned',
    );
    expect(releaseKind(recipe, { ...draft, branch: 'missing' })).toBeNull();
  });

  it('uses the node defaults and includes only required steps', () => {
    expect(installDraft(recipe)).toMatchObject({
      instanceKey: 'beta',
      subfolder: 'sevendays-beta',
      friendlyName: '7 Days to Die Server',
      port: '26900',
    });
    expect(installerSteps(recipe)).toContain('requirements');
    expect(installerSteps({ ...recipe, fields: [] })).not.toContain('requirements');
  });

  it('refreshes release defaults while preserving customized IDs and current requirements', () => {
    const draft = installDraft(recipe);
    draft.inputs.steam_game_server_login_token = 'retained';
    const live = {
      ...recipe,
      default_instance_key: 'charlie',
      default_subfolder: 'sevendays-charlie',
      default_branch_id: 'beta',
      branches: [{ branch_id: 'beta', label: 'Beta' }],
    };
    expect(refreshInstallDraft(live, draft)).toMatchObject({
      branch: 'beta',
      instanceKey: 'charlie',
      inputs: draft.inputs,
    });
    draft.identityCustomized = true;
    expect(refreshInstallDraft(live, draft)).toMatchObject({
      instanceKey: 'beta',
      subfolder: 'sevendays-beta',
    });
    expect(refreshInstallDraft({ ...live, fields: [] }, draft).inputs).toEqual({});
  });

  it('keeps an overhaul branch on refresh and clears it when the profile disappears', () => {
    const draft = changeInstallProfile(recipe, installDraft(recipe), 'undead_legacy');
    draft.archiveSource = '/archives/ul.zip';
    expect(refreshInstallDraft(recipe, draft)).toMatchObject({
      branch: 'v2.6',
      archiveSource: '/archives/ul.zip',
    });
    expect(
      refreshInstallDraft(
        { ...recipe, profiles: [{ profile: 'standard', label: 'Vanilla' }] },
        draft,
      ),
    ).toMatchObject({
      profile: 'standard',
      branch: 'public',
      archiveSource: '',
      friendlyName: '7 Days to Die Server',
    });
    expect(changeInstallProfile(recipe, draft, 'standard')).toMatchObject({
      friendlyName: '7 Days to Die Server',
      branch: 'public',
      archiveSource: '',
    });
    expect(
      changeInstallProfile(recipe, { ...draft, friendlyName: 'Custom name' }, 'standard')
        .friendlyName,
    ).toBe('Custom name');
  });

  it('validates requirements and ports before preflight', () => {
    const draft = installDraft(recipe);
    expect(() => installRequest(recipe, draft)).toThrow('GSLT is required');
    draft.inputs.steam_game_server_login_token = 'bad token';
    expect(() => installRequest(recipe, draft)).toThrow('whitespace');
    draft.inputs.steam_game_server_login_token = 'secret';
    for (const port of ['0', '65536', '12x', '1e3', '１２'])
      expect(() => installRequest(recipe, { ...draft, port })).toThrow('Game port');
    expect(installRequest(recipe, { ...draft, port: '' }).port).toBeNull();
  });

  it('never sends secrets in preflight and clears them after submission', () => {
    const draft = installDraft(recipe);
    draft.inputs.steam_game_server_login_token = 'secret';
    expect(installRequest(recipe, draft, true).inputs).toEqual({
      steam_game_server_login_token: 'preflight-secret',
    });
    expect(installRequest(recipe, draft).inputs).toEqual({
      steam_game_server_login_token: 'secret',
    });
    expect(clearInstallSecrets(recipe, draft).inputs).toEqual({});
    expect(draft.inputs.steam_game_server_login_token).toBe('secret');
  });
});
