// @vitest-environment jsdom
import { describe, expect, it, vi } from 'vitest';
import { portalClock } from './portal-clock';
import { File as NativeFile } from 'node:buffer';
import {
  mirrorData,
  mirrorTimestamp,
  referenceLabel,
  referenceOptions,
  type GitSource,
} from './mirrors';

const source: GitSource = {
  host: 'github',
  repository: 'example/project',
  tracking_mode: 'branch',
  ref: 'main',
};

describe('mirror references', () => {
  it('retains a selected default branch omitted from the bounded provider list', () => {
    const options = [{ tracking_mode: 'branch' as const, ref: 'develop', summary: '' }];
    expect(referenceOptions(options, source).map((option) => option.ref)).toEqual([
      'main',
      'develop',
    ]);
    expect(options).toHaveLength(1);
    expect(referenceOptions(referenceOptions(options, source), source)).toHaveLength(2);
  });

  it('keeps full commit values while shortening their display', () => {
    const ref = 'a'.repeat(40);
    expect(referenceLabel({ ref, tracking_mode: 'pinned_commit', summary: 'Fix updates' })).toBe(
      `${ref.slice(0, 12)} · Fix updates`,
    );
    expect(referenceLabel({ ref: 'feature/updates', tracking_mode: 'branch', summary: '' })).toBe(
      'feature/updates',
    );
  });
});

it('formats browser-local timestamps with explicit UTC hover context', () => {
  const timestamp = '2026-09-06T16:09:23+00:00';
  const clock = portalClock({ date_format: 'year_month_day', use_24_hour_time: true }, 'en-US');
  const result = mirrorTimestamp(timestamp, clock);
  expect(result.text).toBe(clock.dateTime(new Date(timestamp)));
  expect(result.title).toContain('Local: ');
  expect(result.title).toContain('UTC: 2026-09-06, 16:09:23');
});

it('shows safe server messages and mirror-specific validation errors', () => {
  expect(() =>
    mirrorData({
      response: new Response(null, { status: 409 }),
      error: { detail: 'Mirror is busy.' },
    }),
  ).toThrow('Mirror is busy.');
  expect(() =>
    mirrorData({
      response: new Response(null, { status: 422 }),
      error: { detail: [{ msg: 'invalid' }] },
    }),
  ).toThrow('Check the mirror settings');
});

it('streams the File as the request body with URL-encoded metadata', async () => {
  vi.resetModules();
  vi.stubGlobal('File', NativeFile);
  const file = new File(['zip bytes'], 'release.zip', { type: 'application/zip' });
  const fetch = vi.spyOn(globalThis, 'fetch').mockImplementation(async (request) => {
    expect(request).toBeInstanceOf(Request);
    const sent = request as Request;
    const url = new URL(sent.url);
    expect(url.searchParams.get('display_name')).toBe('Example & tools');
    expect(sent.headers.get('content-type')).toBe('application/zip');
    expect(await sent.text()).toBe('zip bytes');
    return new Response(JSON.stringify({ error: null }), {
      headers: { 'content-type': 'application/json' },
    });
  });
  try {
    const { uploadMirror } = await import('./mirrors');
    await uploadMirror(file, {
      project_id: 'example',
      display_name: 'Example & tools',
      filename: file.name,
    });
    expect(fetch).toHaveBeenCalledOnce();
  } finally {
    fetch.mockRestore();
    vi.unstubAllGlobals();
  }
});
