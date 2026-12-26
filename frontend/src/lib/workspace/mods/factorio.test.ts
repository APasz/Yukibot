import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  applyRequest,
  checkPosition,
  checkSequence,
  defaultRelease,
  fileChangeCount,
  requirementText,
  skipped,
  updateChecks,
  type Change,
  type Plan,
  type Preview,
  type Versions,
} from './factorio';

function change(mod_id: string, action: Change['action'], ...parents: string[]): Change {
  return {
    mod_id,
    title: mod_id,
    action,
    installed_version: null,
    target_version: null,
    file_name: null,
    page_url: null,
    reason: null,
    required_by: parents.map((parent) => ({ parent, kind: 'required' })),
  };
}

function plan(...dependencies: Change[]): Plan {
  return {
    game_version: '2.0.68',
    root: change('root', 'keep'),
    additional_roots: [],
    dependencies,
    blocked: null,
    conflicts: [],
    warning: null,
  };
}

it('requires an explicit selection when only older releases are compatible', () => {
  const options: Versions = {
    mod_id: 'root',
    title: 'Root',
    installed_version: '1.10.0',
    game_version: '2.0.68',
    versions: [],
  };
  expect(defaultRelease(options)).toBeUndefined();
  const older = {
    version: '1.9.0',
    action: 'downgrade',
    file_name: 'root_1.9.0.zip',
    released_at: null,
    factorio_version: '2.0',
  } as const;
  options.versions.push(older);
  expect(defaultRelease(options)).toBeUndefined();
  options.versions.unshift({
    ...older,
    version: '1.11.0',
    file_name: 'root_1.11.0.zip',
    action: 'update',
  });
  expect(defaultRelease(options)?.version).toBe('1.11.0');
});

it('counts all uploaded replacements and downloaded dependencies once', () => {
  const batch = plan(
    change('lib', 'install'),
    change('skipped', 'skip'),
    change('existing', 'keep'),
  );
  batch.root = change('root', 'replace');
  batch.additional_roots = [change('a', 'downgrade'), change('b', 'update')];
  expect(fileChangeCount(batch)).toBe(4);
});

it('carries forward only the skips in the revised plan', () => {
  const current = plan(change('a', 'install', 'root'), change('b', 'skip', 'a', 'root'));
  expect(skipped(current)).toEqual(['b']);
  expect(skipped(plan(change('a', 'skip', 'root')))).toEqual(['a']);
});

it('shows the mod that declares each constraint', () => {
  expect(requirementText('lib', { parent: 'root', kind: 'required' })).toBe('root requires lib');
  expect(
    requirementText('lib', { parent: 'root', kind: 'optional', operator: '>=', version: '1.0.0' }),
  ).toBe('root requires lib >= 1.0.0 when enabled');
  expect(requirementText('lib', { parent: 'root', kind: 'incompatible' })).toBe(
    'root cannot run with lib',
  );
});

it('binds both acknowledgements to a reviewed plan and rejects blocked or unavailable previews', () => {
  const preview: Preview = {
    plan: plan(change('lib', 'skip', 'root')),
    preview_id: 'id',
    expires_at: '2030-01-01T00:00:00Z',
  };
  preview.plan.root = change('root', 'update');
  preview.plan.conflicts.push({
    mod_id: 'root',
    requirement: { parent: 'other', kind: 'incompatible' },
  });
  expect(applyRequest('rev', preview, true, false)).toBeUndefined();
  expect(applyRequest('rev', preview, false, true)).toBeUndefined();
  expect(applyRequest('rev', preview, true, true)).toEqual({
    revision: 'rev',
    preview_id: 'id',
    acknowledge_skipped: true,
    acknowledge_conflicts: true,
  });
  expect(applyRequest('rev', { ...preview, preview_id: null }, true, true)).toBeUndefined();
  preview.plan.blocked = 'Stop the server.';
  expect(applyRequest('rev', preview, true, true)).toBeUndefined();
});

it('counts dependency-only changes, blocked changes and failures independently of root updates', () => {
  const result = { message: 'Checked', success: true };
  const update = { ...plan(), root: change('root', 'update') };
  const { checks, notice } = updateChecks('rev', [
    { ...result, id: '1', update, available_version: '1.7.0' },
    { ...result, id: '2', update: { ...update, blocked: 'Missing library.' } },
    { ...result, id: '3', update: plan(change('lib', 'install', 'root')) },
    { ...result, id: '4', update: plan(change('lib', 'keep', 'root')) },
    { id: '5', message: 'Unavailable', success: false },
  ]);
  expect(checks.needsReview).toBe(4);
  expect(checks.rows.get('1')?.availableVersion).toBe('1.7.0');
  expect(checks.rows.get('2')?.availableVersion).toBeUndefined();
  expect(checks.rows.get('4')?.message).toBeFalsy();
  expect(checks.rows.get('5')?.message).toBe('Unavailable');
  expect(checks.rows.get('3')?.status).toBe('dependencies');
  expect(notice).toEqual({
    tone: 'warning',
    message: '5 mods checked · 1 update · 1 dependency change · 1 blocked · 1 failed · 1 current',
  });
});

describe('check progress', () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it('holds every cached name for 100 ms, including the last one', async () => {
    vi.useFakeTimers();
    const names = Array.from({ length: 124 }, (_, i) => 'Mod ' + i);
    const shown: string[] = [];
    const sequence = checkSequence(names, (step) =>
      shown.push(checkPosition(step) + ': ' + step.current_name),
    );
    const done = sequence.finish().then(() => shown.push('Done'));
    expect(shown).toEqual(['001/124: Mod 0']);
    vi.advanceTimersByTime(99);
    expect(shown).toHaveLength(1);
    vi.advanceTimersByTime(1);
    expect(shown[1]).toBe('002/124: Mod 1');
    await vi.advanceTimersByTimeAsync(12_299);
    expect(shown).toEqual(names.map((name, i) => String(i + 1).padStart(3, '0') + '/124: ' + name));
    await vi.advanceTimersByTimeAsync(1);
    await done;
    expect(shown.at(-1)).toBe('Done');
    expect(vi.getTimerCount()).toBe(0);
  });

  it('fills gaps without replaying names or advancing past the reported work', async () => {
    vi.useFakeTimers();
    const shown: (string | null)[] = [];
    const sequence = checkSequence(['A', 'B', 'C', 'D'], (step) => shown.push(step.current_name));
    const report = { action: 'check_update', total: 4, completed: 2, current_name: 'A' } as const;
    vi.advanceTimersByTime(5000);
    expect(shown).toEqual(['A']);
    sequence.report(report);
    sequence.report(report);
    sequence.report({ ...report, completed: 1 });
    expect(shown).toEqual(['A', 'B']);
    vi.advanceTimersByTime(5000);
    expect(shown).toEqual(['A', 'B', 'C']);
    const done = sequence.finish();
    sequence.report({ ...report, completed: 1 });
    vi.advanceTimersByTime(100);
    await done;
    expect(shown).toEqual(['A', 'B', 'C', 'D']);
  });

  it('stops pending names when access is revoked', async () => {
    vi.useFakeTimers();
    const show = vi.fn();
    const sequence = checkSequence(['A', 'B'], show);
    const done = sequence.finish();
    sequence.cancel();
    await done;
    expect(vi.getTimerCount()).toBe(0);
    expect(show).toHaveBeenCalledTimes(1);
  });
});

it.each([
  [0, 4, '01/04'],
  [0, 32, '01/32'],
  [15, 32, '16/32'],
  [0, 100, '001/100'],
  [11, 124, '012/124'],
  [123, 124, '124/124'],
  [124, 124, '124/124'],
] as const)(
  'shows the active position after %i completions out of %i',
  (completed, total, expected) => {
    expect(checkPosition({ completed, total })).toBe(expected);
  },
);

it('retains other rows for the same revision and reports only the latest batch in the toast', () => {
  const results = Array.from({ length: 8 }, (_, i) => ({
    id: String(i),
    success: true,
    message: 'Checked',
    update: i < 2 ? { ...plan(), root: change('root', 'update') } : plan(),
  }));
  const { checks, notice } = updateChecks('rev', results);
  expect(notice).toEqual({
    tone: 'positive',
    message: '8 mods checked · 2 updates · 6 current',
  });
  const current = [{ id: '0', message: 'Checked', success: true, update: plan() }];
  const partial = updateChecks('rev', current, checks);
  expect(partial.notice.message).toBe('1 mod checked · 1 current');
  expect(partial.checks.rows.size).toBe(8);
  expect(partial.checks.rows.get('1')?.status).toBe('update');
  expect(partial.checks.needsReview).toBe(1);
  expect(checks.needsReview).toBe(2);
  const fresh = updateChecks('next', current, partial.checks);
  expect(fresh.checks.rows.size).toBe(1);
  expect(fresh.checks.needsReview).toBe(0);
});
