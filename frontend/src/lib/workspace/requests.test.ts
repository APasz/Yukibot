// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { multipartUpload, singleUpload } from './requests';

afterEach(() => {
  vi.unstubAllGlobals();
});

it('labels each request once and keeps every multipart file in order', () => {
  const files = ['山.sbp', '山.sbpcfg'].map((name) => new File(['data'], name));
  const batch = multipartUpload(files);
  expect(batch.headers['X-Upload-Label']).toBe('2%20files');
  expect(batch.bodySerializer().getAll('upload')).toEqual(files);
  expect(singleUpload(files[0]!).headers['X-Upload-Label']).toBe(encodeURIComponent('山.sbp'));
  expect(() => multipartUpload([])).toThrow(/at least one file/);
});

it('only warns before leaving while an upload request is outstanding', async () => {
  const warn = () => !window.dispatchEvent(new Event('beforeunload', { cancelable: true }));
  const request = new Request('https://example.test/upload');
  const upload = singleUpload(new File(['data'], 'file.zip'));
  let fail!: (error: Error) => void;
  const second = new Promise<Response>((_, reject) => {
    fail = reject;
  });
  vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(new Response()).mockReturnValueOnce(second));
  expect(warn()).toBe(false);
  const a = upload.fetch(request);
  const b = upload.fetch(request);
  expect(warn()).toBe(true);
  await a;
  expect(warn()).toBe(true);
  fail(new Error('Disconnected'));
  await expect(b).rejects.toThrow('Disconnected');
  expect(warn()).toBe(false);
});
