import { describe, expect, it } from 'vitest';
import { branchKind, orderedBranches } from './releases';
import {
  changeInstallProfile,
  changeFactorioAccess,
  changeFactorioCredential,
  changeAuthenticationSource,
  selectCredentialSource,
  clearInstallSecrets,
  installDraft,
  installFields,
  installerSteps,
  softwareChoices,
  installRequest,
  minecraftHeapScale,
  refreshInstallDraft,
  releaseKind,
  stepMinecraftHeap,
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
      expect(orderedBranches(branches).map((branch) => branch.branch_id)).toEqual([
        'public',
        experimentalBranchId,
        'v3.5',
        'temporary_1_56',
        'v2.6',
      ]);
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
    expect(branchKind({ branch_id, label })).toBe(kind);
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
      friendlyName: '7 Days to Die',
      port: '26900',
    });
    expect(installerSteps(recipe)).toContain('requirements');
    expect(installerSteps({ ...recipe, fields: [] })).not.toContain('requirements');
  });

  const minecraft: InstallRecipe = {
    ...recipe,
    scope: 'minecraft',
    label: 'Minecraft',
    default_port: 25565,
    default_branch_id: '1.20.1',
    branches: [{ branch_id: '1.20.1', label: '1.20.1', minecraft_loaders: ['fabric', 'forge'] }],
    fields: [],
    profiles: [{ profile: 'standard', label: 'Standard' }],
  };
  it('shows server software only for Minecraft and uses the selected node’s capabilities', () => {
    expect(installerSteps(recipe)).not.toContain('software');
    expect(installerSteps(minecraft)).toEqual([
      'node',
      'app',
      'software',
      'release',
      'server',
      'review',
    ]);
    const vanilla = { branch_id: '1.12.2', label: '1.12.2' };
    const olderNode = { ...minecraft, branches: [vanilla] };
    expect(softwareChoices(olderNode)).toEqual([{ id: 'vanilla', releases: [vanilla] }]);
    expect(softwareChoices({ ...minecraft, branches: [...minecraft.branches, vanilla] })).toEqual([
      { id: 'vanilla', releases: [...minecraft.branches, vanilla] },
      { id: 'fabric', releases: minecraft.branches },
      { id: 'forge', releases: minecraft.branches },
    ]);
  });
  it('orders each software choice by version without changing the node response', () => {
    const branches: InstallRecipe['branches'] = [
      ...minecraft.branches,
      { branch_id: '1.21.1', label: '1.21.1', minecraft_loaders: ['fabric', 'neoforge'] },
      { branch_id: '26.4.1', label: 'Latest stable' },
      { branch_id: '1.21.11', label: '1.21.11', minecraft_loaders: ['fabric'] },
    ];
    const choices = softwareChoices({ ...minecraft, branches });
    expect(choices.map(({ id, releases }) => [id, releases.map((item) => item.branch_id)])).toEqual(
      [
        ['vanilla', ['26.4.1', '1.21.11', '1.21.1', '1.20.1']],
        ['fabric', ['1.21.11', '1.21.1', '1.20.1']],
        ['forge', ['1.20.1']],
        ['neoforge', ['1.21.1']],
      ],
    );
    expect(branches[0]?.branch_id).toBe('1.20.1');
  });

  it('clears a stale loader and keeps the requested build independent of the draft', () => {
    const release = '1.21.1';
    const supported: InstallRecipe = {
      ...minecraft,
      default_branch_id: release,
      branches: [{ branch_id: release, label: release, minecraft_loaders: ['fabric', 'neoforge'] }],
    };
    const draft = installDraft(supported);
    draft.minecraft = { accept_eula: true, rcon_port: 25575, max_heap_gib: 4 };
    draft.minecraft.mod_loader = { loader: 'fabric', version: '' };
    expect(() => installRequest(supported, draft)).toThrow('loader build');
    draft.minecraft.mod_loader.version = '0.19.5';
    const request = installRequest(supported, draft);
    draft.minecraft.mod_loader.version = '0.20.1';
    expect(request.minecraft?.mod_loader?.version).toBe('0.19.5');
    const refreshed = refreshInstallDraft(minecraft, draft);
    expect(refreshed.minecraft?.mod_loader).toBeUndefined();
    const vanillaOnly = { ...supported, branches: [{ branch_id: release, label: release }] };
    expect(refreshInstallDraft(vanillaOnly, draft).minecraft?.mod_loader).toBeUndefined();
    expect(() => installRequest(vanillaOnly, draft)).toThrow('loader build');
    expect(draft.minecraft.mod_loader.version).toBe('0.20.1');
  });

  it('allows Fabric and Forge and rejects NeoForge on Minecraft 1.20.1', () => {
    const draft = installDraft(minecraft);
    draft.minecraft = {
      accept_eula: true,
      rcon_port: 25575,
      max_heap_gib: 4,
      mod_loader: { loader: 'fabric', version: '0.14.19' },
    };
    expect(installRequest(minecraft, draft)).toMatchObject({
      branch_id: '1.20.1',
      minecraft: { mod_loader: { loader: 'fabric', version: '0.14.19' } },
    });
    draft.minecraft.mod_loader = { loader: 'forge', version: '47.4.10' };
    expect(installRequest(minecraft, draft).minecraft?.mod_loader).toEqual(
      draft.minecraft.mod_loader,
    );
    draft.minecraft.mod_loader = { loader: 'neoforge', version: '21.1.9' };
    expect(() => installRequest(minecraft, draft)).toThrow('loader build');
  });

  it('defaults to the recommended Java version and drops unavailable choices on refresh', () => {
    const managed: InstallRecipe = {
      ...minecraft,
      branches: [{ ...minecraft.branches[0]!, java_versions: [17, 21, 25] }],
    };
    const draft = installDraft(managed);
    draft.minecraft = { accept_eula: true, rcon_port: 25575, max_heap_gib: 4 };
    expect(installRequest(managed, draft).minecraft?.java_major).toBe(17);
    draft.minecraft.java_major = 21;
    expect(installRequest(managed, refreshInstallDraft(managed, draft)).minecraft?.java_major).toBe(
      21,
    );
    const legacy = refreshInstallDraft(minecraft, draft);
    expect(installRequest(minecraft, legacy).minecraft).not.toHaveProperty('java_major');
    expect(draft.minecraft.java_major).toBe(21);
    draft.minecraft.java_major = 8;
    expect(() => installRequest(managed, draft)).toThrow('Java version');
  });

  it('validates vanilla settings and requires consent for each new install', () => {
    const draft = installDraft(minecraft);
    expect(draft.minecraft).toEqual({ accept_eula: false, rcon_port: 25575, max_heap_gib: 4 });
    expect(() => installRequest(minecraft, draft, true)).toThrow('EULA');
    draft.minecraft = { accept_eula: true, rcon_port: 25565, max_heap_gib: 6 };
    draft.port = '';
    expect(() => installRequest(minecraft, draft)).toThrow('different');
    for (const port of [null, 0, 1.5, 65536]) {
      draft.minecraft.rcon_port = port;
      expect(() => installRequest(minecraft, draft)).toThrow('RCON port');
    }
    draft.minecraft.rcon_port = 25675;
    const request = installRequest(minecraft, draft);
    expect(request).toMatchObject({ branch_id: '1.20.1', minecraft: draft.minecraft, inputs: {} });
    expect(installRequest(minecraft, draft, true)).toEqual(request);
    for (const heap of [null, 0, 1.5, NaN, Number.MAX_SAFE_INTEGER + 1]) {
      draft.minecraft.max_heap_gib = heap;
      expect(() => installRequest(minecraft, draft)).toThrow('whole number');
    }
    expect(request.minecraft?.max_heap_gib).toBe(6);
    expect(installDraft(minecraft).minecraft?.accept_eula).toBe(false);
    expect(installDraft(recipe).minecraft).toBeNull();
  });

  it('steps from incomplete or custom heap edits without rounding past a valid size', () => {
    expect(stepMinecraftHeap(null, 'higher')).toBe(minecraftHeapScale.min);
    expect(stepMinecraftHeap(0, 'lower')).toBe(minecraftHeapScale.min);
    expect(stepMinecraftHeap(1.5, 'higher')).toBe(2);
    expect(stepMinecraftHeap(1.5, 'lower')).toBe(1);
    expect(stepMinecraftHeap(Number.MAX_SAFE_INTEGER, 'higher')).toBe(Number.MAX_SAFE_INTEGER);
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

  it('rejects a profile outside the available choices before changing the draft', () => {
    const draft = installDraft(recipe);
    expect(() => changeInstallProfile(recipe, draft, 'unknown')).toThrow('profile is unavailable');
    expect(draft).toEqual(installDraft(recipe));
  });

  it('keeps an overhaul branch on refresh and clears it when the profile disappears', () => {
    const draft = changeInstallProfile(recipe, installDraft(recipe), 'undead_legacy');
    draft.archiveSource = '/archives/ul.zip';
    expect(refreshInstallDraft(recipe, draft)).toMatchObject({
      branch: 'v2.6',
      archiveSource: '/archives/ul.zip',
      friendlyName: '7D2D Undead Legacy',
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
      friendlyName: '7 Days to Die',
    });
    expect(changeInstallProfile(recipe, draft, 'standard')).toMatchObject({
      friendlyName: '7 Days to Die',
      branch: 'public',
      archiveSource: '',
    });
    expect(
      changeInstallProfile(recipe, { ...draft, friendlyName: 'Custom name' }, 'standard')
        .friendlyName,
    ).toBe('Custom name');
    expect(
      changeInstallProfile(
        recipe,
        { ...installDraft(recipe), friendlyName: 'Custom name' },
        'undead_legacy',
      ).friendlyName,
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

const factorioRecipe: InstallRecipe = {
  ...recipe,
  scope: 'factorio',
  label: 'Factorio',
  default_port: 34197,
  default_branch_id: 'stable',
  profiles: [{ profile: 'standard', label: 'Standard' }],
  branches: [
    { branch_id: 'stable', label: 'Stable' },
    { branch_id: 'experimental', label: 'Experimental' },
  ],
  fields: [
    { key: 'factorio_username', label: 'Factorio username', kind: 'text', required: false },
    { key: 'factorio_token', label: 'Factorio token', kind: 'password', required: false },
    {
      key: 'factorio_password',
      label: 'Factorio account password',
      kind: 'password',
      required: false,
    },
  ],
};

describe('Factorio installation access', () => {
  const source = {
    app_name: 'factorio_alpha',
    label: 'Factory Alpha',
    username: 'factory',
    credential_kinds: ['factorio_token', 'factorio_password'] as const,
  };

  it('requires an existing source and sends its reference without manual credentials', () => {
    let draft = changeFactorioAccess(installDraft(factorioRecipe), true);
    draft.inputs = { factorio_username: 'manual-user', factorio_token: 'manual-secret' };
    draft = changeAuthenticationSource(draft, 'existing');
    expect(draft.inputs).toEqual({});
    expect(() => installRequest(factorioRecipe, draft)).toThrow('Choose a Factorio instance');
    draft = selectCredentialSource(draft, 'other-node', {
      ...source,
      credential_kinds: [...source.credential_kinds],
    });
    expect(draft.credentialKind).toBe('factorio_token');
    expect(installFields(factorioRecipe, draft)).toEqual([]);
    expect(installRequest(factorioRecipe, draft)).toMatchObject({
      inputs: {},
      credential_source: {
        node_name: 'other-node',
        app_name: 'factorio_alpha',
        kind: 'factorio_token',
      },
    });
    draft = changeFactorioCredential(draft, 'factorio_password');
    expect(installRequest(factorioRecipe, draft, true).credential_source?.kind).toBe(
      'factorio_password',
    );
    draft = changeAuthenticationSource(draft, 'manual');
    expect(draft.credentialSource).toBeNull();
    expect(draft.inputs).toEqual({});
  });

  it('selects saved passwords when no token is available and clears references for direct connect', () => {
    let draft = selectCredentialSource(
      changeFactorioAccess(installDraft(factorioRecipe), true),
      'erin',
      { ...source, credential_kinds: ['factorio_password'] },
    );
    expect(draft.credentialKind).toBe('factorio_password');
    draft = changeFactorioAccess(draft, false);
    expect(draft.credentialSource).toBeNull();
    expect(installRequest(factorioRecipe, draft)).not.toHaveProperty('credential_source');
  });

  it('rejects unavailable credential sources', () => {
    const draft = changeFactorioAccess(installDraft(factorioRecipe), true);
    expect(() =>
      selectCredentialSource(draft, 'erin', { ...source, credential_kinds: [] }),
    ).toThrow('no usable saved authentication');
  });

  it('defaults to direct connect without credentials', () => {
    const draft = installDraft(factorioRecipe);
    expect(installFields(factorioRecipe, draft)).toEqual([]);
    expect(installRequest(factorioRecipe, draft)).toMatchObject({
      branch_id: 'stable',
      public_listing: false,
      inputs: {},
    });
  });

  it.each(['factorio_token', 'factorio_password'] as const)(
    'requires a username and selected credential, %s, for public listing',
    (kind) => {
      let draft = changeFactorioCredential(
        changeFactorioAccess(installDraft(factorioRecipe), true),
        kind,
      );
      expect(() => installRequest(factorioRecipe, draft)).toThrow('username is required');
      draft.inputs.factorio_username = 'factory';
      expect(() => installRequest(factorioRecipe, draft)).toThrow('is required');
      const secret = kind === 'factorio_password' ? ' secret with spaces ' : 'secret-token';
      draft.inputs[kind] = secret;
      expect(installRequest(factorioRecipe, draft, true).inputs).toEqual({
        factorio_username: 'factory',
        [kind]: 'preflight-secret',
      });
      expect(installRequest(factorioRecipe, draft).inputs).toEqual({
        factorio_username: 'factory',
        [kind]: secret,
      });
      expect(clearInstallSecrets(factorioRecipe, draft).inputs).toEqual({
        factorio_username: 'factory',
      });
    },
  );

  it('clears credentials when changing authentication or disabling public listing', () => {
    let draft = changeFactorioAccess(installDraft(factorioRecipe), true);
    draft.inputs = { factorio_username: 'factory', factorio_token: 'token' };
    draft = changeFactorioCredential(draft, 'factorio_password');
    expect(draft.inputs).toEqual({ factorio_username: 'factory' });
    expect(installFields(factorioRecipe, draft).map((field) => field.key)).toEqual([
      'factorio_username',
      'factorio_password',
    ]);
    draft.inputs.factorio_password = 'password';
    draft = changeFactorioAccess(draft, false);
    expect(draft.inputs).toEqual({});
    expect(installRequest(factorioRecipe, draft).inputs).toEqual({});
  });

  it('preserves a password made entirely of whitespace', () => {
    const draft = changeFactorioCredential(
      changeFactorioAccess(installDraft(factorioRecipe), true),
      'factorio_password',
    );
    draft.inputs = { factorio_username: 'factory', factorio_password: '   ' };
    expect(installRequest(factorioRecipe, draft).inputs?.factorio_password).toBe('   ');
  });
});

describe('BeamMP installation', () => {
  const beammp: InstallRecipe = {
    ...recipe,
    scope: 'beammp',
    label: 'BeamMP',
    default_port: 30814,
    default_branch_id: 'v3.9.3',
    branches: [{ branch_id: 'v3.9.3', label: 'Latest stable (v3.9.3)' }],
    fields: [{ key: 'beammp_auth_key', label: 'BeamMP AuthKey', kind: 'password', required: true }],
  };

  it('requires and masks a manual key until submission', () => {
    const draft = installDraft(beammp);
    expect(() => installRequest(beammp, draft)).toThrow('AuthKey is required');
    for (const invalid of ['bad key', 'bad\u200bkey', 'bad\u0000key', 'preflight-secret']) {
      draft.inputs.beammp_auth_key = invalid;
      expect(() => installRequest(beammp, draft, true)).toThrow('AuthKey');
    }
    draft.inputs.beammp_auth_key = ' secret-key ';
    expect(installRequest(beammp, draft, true).inputs).toEqual({
      beammp_auth_key: 'preflight-secret',
    });
    expect(installRequest(beammp, draft)).toMatchObject({
      inputs: { beammp_auth_key: 'secret-key' },
      public_listing: false,
      port: 30814,
    });
    expect(clearInstallSecrets(beammp, draft).inputs).toEqual({});
  });

  it('copies by reference without a username and clears manual keys on switching', () => {
    let draft = installDraft(beammp);
    draft.inputs.beammp_auth_key = 'manual-key';
    draft = changeAuthenticationSource(draft, 'existing');
    expect(draft.inputs).toEqual({});
    expect(() => installRequest(beammp, draft)).toThrow('Choose a BeamMP instance');
    draft = selectCredentialSource(draft, 'erin', {
      label: 'Alpha',
      app_name: 'beammp_alpha',
      credential_kinds: ['beammp_auth_key'],
    });
    expect(installFields(beammp, draft)).toEqual([]);
    for (const preflight of [true, false])
      expect(installRequest(beammp, draft, preflight)).toMatchObject({
        public_listing: false,
        inputs: {},
        credential_source: { node_name: 'erin', app_name: 'beammp_alpha', kind: 'beammp_auth_key' },
      });
    draft = changeAuthenticationSource(draft, 'manual');
    expect(draft.credentialSource).toBeNull();
    expect(draft.inputs).toEqual({});
  });
});
