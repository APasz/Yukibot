import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

type Callback = (() => void) | null;

function openRequest() {
  const read = { result: undefined, onsuccess: null as Callback, onerror: null as Callback };
  const connection = {
    close: vi.fn(),
    onclose: null as Callback,
    onversionchange: null as Callback,
    transaction: () => ({
      objectStore: () => ({
        get: () => {
          queueMicrotask(() => read.onsuccess?.());
          return read;
        },
      }),
    }),
  };
  return {
    result: connection,
    error: null as DOMException | null,
    onsuccess: null as Callback,
    onerror: null as Callback,
    onblocked: null as Callback,
    onupgradeneeded: null as Callback,
  };
}

beforeEach(() => vi.resetModules());
afterEach(() => vi.unstubAllGlobals());

describe('network draft storage recovery', () => {
  it('retries opening storage after a transient failure', async () => {
    const request = openRequest();
    const failure = new DOMException('Storage temporarily unavailable', 'InvalidStateError');
    const open = vi
      .fn()
      .mockImplementationOnce(() => {
        throw failure;
      })
      .mockImplementation(() => {
        queueMicrotask(() => request.onsuccess?.());
        return request;
      });
    vi.stubGlobal('indexedDB', { open });
    const { readDraft } = await import('./drafts');
    await expect(readDraft('42')).rejects.toBe(failure);
    await expect(readDraft('42')).resolves.toBeNull();
    expect(open).toHaveBeenCalledTimes(2);
  });

  it('closes a late connection from a blocked request and allows recovery', async () => {
    const blocked = openRequest();
    const recovered = openRequest();
    const open = vi
      .fn()
      .mockReturnValueOnce(blocked)
      .mockImplementation(() => {
        queueMicrotask(() => recovered.onsuccess?.());
        return recovered;
      });
    vi.stubGlobal('indexedDB', { open });
    const { readDraft } = await import('./drafts');
    const first = readDraft('42');
    blocked.onblocked?.();
    await expect(first).rejects.toThrow('blocked by another open tab');
    blocked.onsuccess?.();
    expect(blocked.result.close).toHaveBeenCalledOnce();
    await expect(readDraft('42')).resolves.toBeNull();
    expect(open).toHaveBeenCalledTimes(2);
  });

  it.each(['onclose', 'onversionchange'] as const)('reopens after %s', async (event) => {
    const requests: ReturnType<typeof openRequest>[] = [];
    const open = vi.fn(() => {
      const request = openRequest();
      requests.push(request);
      queueMicrotask(() => request.onsuccess?.());
      return request;
    });
    vi.stubGlobal('indexedDB', { open });
    const { readDraft } = await import('./drafts');
    await expect(readDraft('42')).resolves.toBeNull();
    requests[0]!.result[event]?.();
    await expect(readDraft('42')).resolves.toBeNull();
    expect(open).toHaveBeenCalledTimes(2);
  });
});
