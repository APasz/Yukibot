import { get } from 'svelte/store';
import { expect, it } from 'vitest';
import { NotificationCenter } from '../../notifications/center';
import { textLimits } from '../../notifications/contracts';
import { metadataNotices } from './metadataNotices';
import {
  fileChanges,
  fileReference,
  inProgress,
  launcher,
  matchingEntries,
  missingFiles,
  retainChoices,
  type Job,
  type Match,
  type Preview,
  type Provider,
} from './metadata';

const providers: Provider[] = ['MODRINTH', 'CURSEFORGE'];
const path = { node_name: 'erin', app_name: 'minecraft' };
const modrinth = 'https://modrinth.com/mod/example/version/v2';
const curseforge = 'https://www.curseforge.com/minecraft/mc-mods/example/files/456';
const reference = { project_id: 123, file_id: 456 };
const preview: Preview = {
  current: { curseforge },
  proposed: { modrinth, curseforge },
  clear: [],
  mod_pages: [],
  provider_errors: [],
  curseforge_api_available: true,
};

it('combines file choices while omitting unchanged or failed providers', () => {
  expect(fileChanges(preview, providers)).toEqual({ launcher_urls: { modrinth }, clear: [] });
  const choice = { provider: 'CURSEFORGE', reference } as const;
  expect(fileChanges(preview, providers, choice)).toEqual({
    launcher_urls: { modrinth, curseforge_reference: reference },
    clear: [],
  });
  const failed: Preview = {
    ...preview,
    provider_errors: [{ provider: 'CURSEFORGE', message: 'Offline' }],
  };
  expect(fileChanges(failed, providers, undefined, true).launcher_urls).toEqual({ modrinth });
  expect(fileChanges(preview, providers, undefined, true).launcher_urls).toEqual({
    modrinth,
    curseforge,
  });
});

it('drops releases from a replaced project without losing the other provider', () => {
  expect(
    fileChanges({ ...preview, current: {} }, providers, {
      page: { name: 'Modrinth', url: 'https://modrinth.com/mod/replacement' },
      provider: 'MODRINTH',
      project_id: 'replacement',
      title: 'Replacement',
      loaders: [],
      game_versions: [],
      confidence: 'possible',
      match_reasons: ['name'],
    }),
  ).toEqual({ launcher_urls: { curseforge }, clear: [] });
});

it('preserves explicit clears, replaces them on selection and keeps ID-only files distinct', () => {
  const clear = fileChanges(preview, providers, { provider: 'CURSEFORGE', url: null });
  expect(clear).toEqual({ launcher_urls: { modrinth }, clear: ['CURSEFORGE'] });
  const cleared = { ...preview, clear: clear.clear, proposed: { modrinth } };
  expect(fileChanges(cleared, providers)).toEqual(clear);
  expect(fileChanges(cleared, providers, { provider: 'CURSEFORGE', url: curseforge })).toEqual({
    launcher_urls: { modrinth, curseforge },
    clear: [],
  });
  const proposed = { curseforge_reference: reference };
  expect(fileReference(proposed, 'CURSEFORGE')).toContain('456');
  expect(fileReference(proposed, 'MODRINTH')).toBeNull();
  expect(fileChanges({ ...preview, proposed }, providers).launcher_urls).toEqual(proposed);
  expect(() => launcher('STEAM')).toThrow('Unsupported launcher provider');
});

it('detects gaps without undoing clears or dropping the other provider’s review', () => {
  const previous: Preview = {
    ...preview,
    proposed: { modrinth },
    pages: { providers: [{ provider: 'MODRINTH', candidates: [] }] },
    suggested_mod_type: 'client',
    suggestion_provider: 'MODRINTH',
    provider_errors: [{ provider: 'CURSEFORGE', message: 'Unavailable' }],
  };
  const gaps = missingFiles(previous, providers);
  expect(gaps).toEqual(['CURSEFORGE']);
  expect(missingFiles({ ...previous, clear: gaps }, providers)).toEqual([]);
  const next = retainChoices(preview, previous, gaps);
  expect(next.pages).toEqual(previous.pages);
  expect(next.suggested_mod_type).toBe('client');
  expect(next.provider_errors).toEqual([]);
  const replaced = retainChoices(preview, previous, ['MODRINTH']);
  expect(replaced.pages).toBeNull();
  expect(replaced.suggested_mod_type).toBeUndefined();
  expect(replaced.provider_errors).toEqual(previous.provider_errors);
});

it('keeps polling a cancellation until the node reports a terminal state', () => {
  const job: Job = { kind: 'apply', state: 'running', staged: 2, total: 4, job_id: 'example' };
  expect(inProgress(job)).toBe(true);
  expect(inProgress({ ...job, state: 'cancel_requested' })).toBe(true);
  for (const state of ['failed', 'succeeded', 'cancelled'] as const)
    expect(inProgress({ ...job, state })).toBe(false);
  expect(inProgress(null)).toBe(false);
});

it('announces a tracked job once and ignores historical results', () => {
  const center = new NotificationCenter({ ownerId: '123' });
  const notices = metadataNotices(center, path);
  const job: Job = { job_id: 'sample', kind: 'apply', state: 'running', total: 1, staged: 0 };
  const failed: Job = { ...job, state: 'failed', detail: 'Disk full.' };
  expect(notices.observe(failed)).toBe(false);
  notices.observe(job);
  notices.observe({ ...job, state: 'cancel_requested' });
  expect(get(center).active).toHaveLength(0);
  expect(notices.observe(failed)).toBe(true);
  expect(notices.observe(failed)).toBe(false);
  const { active } = get(center);
  expect(active).toHaveLength(1);
  expect(active[0]?.notification).toMatchObject({
    tone: 'negative',
    message: 'Metadata update failed. No changes were saved.',
    details: 'Disk full.',
  });
});

it('keeps the preservation notice visible even for long provider errors', () => {
  const center = new NotificationCenter({ ownerId: '123' });
  const notices = metadataNotices(center, path);
  notices.lookup({
    ...preview,
    provider_errors: [{ provider: 'CURSEFORGE', message: 'x'.repeat(textLimits.message) }],
  });
  const { active } = get(center);
  expect(active).toHaveLength(1);
  const notification = active[0]?.notification;
  expect(notification).toMatchObject({ tone: 'warning' });
  expect(notification?.message).toContain('Saved data for unavailable providers will be kept.');
  expect(notification?.message).toContain('CurseForge');
  expect(notification?.message.length).toBeLessThanOrEqual(textLimits.message);
});

it('matches names and filenames within the chosen result status', () => {
  const one: Match = {
    id: '1',
    name: 'sky.jar',
    friendly: 'Night lights',
    status: 'exact',
    matched_providers: ['MODRINTH'],
    mod_pages: [],
    launcher_urls: { modrinth },
    suggested_mod_type: 'client',
    can_apply_type: true,
  };
  const two: Match = {
    ...one,
    id: '2',
    name: 'sky-v2.jar',
    friendly: 'Daylight',
    status: 'unmatched',
    matched_providers: [],
    launcher_urls: {},
    suggested_mod_type: null,
    can_apply_type: false,
  };
  const entries = [one, two];
  expect(matchingEntries(entries, '', 'all')).toBe(entries);
  expect(matchingEntries(entries, ' SKY ', 'unmatched')).toEqual([two]);
  expect(matchingEntries(entries, 'Night', 'exact')).toEqual([one]);
  expect(matchingEntries(entries, 'v2', 'exact')).toEqual([]);
});
