// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { failurePage } from './page-failure';
import {
  clearRecoveryAttempt,
  monitorRecovery,
  readStatusDocument,
  type RecoveryResult,
} from './status';

beforeEach(() => {
  vi.useFakeTimers();
  vi.spyOn(document, 'hidden', 'get').mockReturnValue(false);
});
afterEach(() => {
  document.body.replaceChildren();
  clearRecoveryAttempt();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

function recovery(check: (signal: AbortSignal) => Promise<RecoveryResult>) {
  const lifetime = new AbortController();
  const onready = vi.fn();
  const onexpired = vi.fn();
  const onstate = vi.fn();
  const done = monitorRecovery({ signal: lifetime.signal, check, onstate, onready, onexpired });
  return { lifetime, onready, onexpired, onstate, done };
}

describe('error document bootstrap', () => {
  it('fails explicitly for missing or invalid embedded content', () => {
    expect(() => readStatusDocument(document)).toThrow('missing');
    const script = document.createElement('script');
    script.type = 'application/json';
    script.id = 'yukibot-status';
    script.textContent = JSON.stringify({ page: { title: 'Missing fields' } });
    document.body.append(script);
    expect(() => readStatusDocument(document)).toThrow('invalid');
  });
});

describe('live page errors', () => {
  it('resolves a complete HTTP page for every client and server error', () => {
    for (let status = 400; status < 600; status++) {
      const page = failurePage({ status, message: 'Failed', retrying: false }, 'erin');
      expect(page.badge_text).toBe(String(status));
      expect(page.icon_markup).toContain('<svg');
      expect(page.retry_url).toBeNull();
    }
  });

  it('shows a connection error without inventing an HTTP status when the network fails', () => {
    const page = failurePage({ message: 'Failed to fetch', retrying: true }, 'erin / ets_alpha');
    expect(page.title).toBe('Connection interrupted');
    expect(page.badge_text).toBe('Reconnecting');
    expect(page.icon_markup).toContain('<svg');
    expect(page.detail_text).toBe('Failed to fetch');
    expect(page.context_label).toBe('erin / ets_alpha');
  });

  it('retains an unlisted HTTP code when using a generic error page', () => {
    const page = failurePage({ status: 507, message: 'Storage full', retrying: true }, 'erin');
    expect(page.title).toBe('Server error');
    expect(page.badge_text).toBe('507');
  });
});

describe('automatic error recovery', () => {
  it('does not retry the same failed document again when only the fragment changes', async () => {
    const original = location.href;
    try {
      const check = vi.fn().mockResolvedValue('ready');
      await recovery(check).done;
      history.replaceState(null, '', '#console');
      const repeated = recovery(check);
      await repeated.done;
      expect(check).toHaveBeenCalledOnce();
      expect(repeated.onstate).toHaveBeenLastCalledWith('paused');
    } finally {
      history.replaceState(null, '', original);
    }
  });

  it('pauses after an automatic retry returns to the same failed page, and lets manual retry resume', async () => {
    const check = vi.fn().mockResolvedValue('ready');
    await recovery(check).done;
    const repeated = recovery(check);
    await repeated.done;
    expect(check).toHaveBeenCalledOnce();
    expect(repeated.onstate).toHaveBeenLastCalledWith('paused');
    expect(repeated.onready).not.toHaveBeenCalled();
    clearRecoveryAttempt();
    const manual = recovery(check);
    await manual.done;
    expect(manual.onready).toHaveBeenCalledOnce();
  });

  it('keeps manual recovery available when browser storage is unavailable', async () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('Storage unavailable');
    });
    const check = vi.fn().mockResolvedValue('ready');
    const state = recovery(check);
    await state.done;
    expect(check).not.toHaveBeenCalled();
    expect(state.onstate).toHaveBeenLastCalledWith('paused');
  });

  it('consumes the unsuccessful automatic attempt so a browser reload can try again', async () => {
    const check = vi.fn().mockResolvedValue('ready');
    await recovery(check).done;
    const failedReturn = recovery(check);
    await failedReturn.done;
    expect(failedReturn.onready).not.toHaveBeenCalled();
    const reloaded = recovery(check);
    await reloaded.done;
    expect(reloaded.onready).toHaveBeenCalledOnce();
    expect(check).toHaveBeenCalledTimes(2);
  });

  it('expires old attempts after recovery to a legacy page that cannot clear Svelte state', async () => {
    const check = vi.fn().mockResolvedValue('ready');
    await recovery(check).done;
    await vi.advanceTimersByTimeAsync(60_001);
    const laterOutage = recovery(check);
    await laterOutage.done;
    expect(laterOutage.onready).toHaveBeenCalledOnce();
    expect(check).toHaveBeenCalledTimes(2);
  });

  it('pauses rather than automatically reloading with corrupt saved recovery state', async () => {
    vi.spyOn(Storage.prototype, 'getItem').mockReturnValue('{"destination":42}');
    const check = vi.fn().mockResolvedValue('ready');
    const state = recovery(check);
    await state.done;
    expect(check).not.toHaveBeenCalled();
    expect(state.onstate).toHaveBeenLastCalledWith('paused');
  });

  it('backs off, tolerates outages, and returns to the original page once ready', async () => {
    const check = vi
      .fn<(signal: AbortSignal) => Promise<RecoveryResult>>()
      .mockResolvedValueOnce('waiting')
      .mockRejectedValueOnce(new Error('Offline'))
      .mockResolvedValueOnce('ready');
    const state = recovery(check);
    await vi.advanceTimersByTimeAsync(0);
    expect(check).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(1999);
    expect(check).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(1);
    expect(check).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(4000);
    await state.done;
    expect(state.onready).toHaveBeenCalledOnce();
    expect(state.onstate).toHaveBeenLastCalledWith('recovered');
    expect(state.onexpired).not.toHaveBeenCalled();
  });

  it.each(['expired', 'forbidden'] as const)(
    'stops polling after access becomes %s',
    async (result) => {
      const check = vi.fn().mockResolvedValue(result);
      const state = recovery(check);
      await state.done;
      await vi.advanceTimersByTimeAsync(60000);
      expect(check).toHaveBeenCalledOnce();
      expect(state.onready).not.toHaveBeenCalled();
      if (result === 'expired') expect(state.onexpired).toHaveBeenCalledOnce();
      else expect(state.onstate).toHaveBeenLastCalledWith('paused');
    },
  );

  it('resets the retry delay even when a tab returns before the cancelled wait settles', async () => {
    const hidden = vi.spyOn(document, 'hidden', 'get');
    const check = vi.fn().mockResolvedValue('waiting');
    const state = recovery(check);
    await vi.advanceTimersByTimeAsync(2000);
    expect(check).toHaveBeenCalledTimes(2);
    for (const value of [true, false]) {
      hidden.mockReturnValue(value);
      document.dispatchEvent(new Event('visibilitychange'));
    }
    await vi.advanceTimersByTimeAsync(0);
    expect(check).toHaveBeenCalledTimes(3);
    check.mockResolvedValue('ready');
    await vi.advanceTimersByTimeAsync(2000);
    expect(state.onready).toHaveBeenCalledOnce();
    await state.done;
  });

  it('cancels hidden requests and checks immediately when the tab returns', async () => {
    const hidden = vi.spyOn(document, 'hidden', 'get');
    let requestSignal: AbortSignal | undefined;
    const check = vi
      .fn<(signal: AbortSignal) => Promise<RecoveryResult>>()
      .mockImplementationOnce((signal) => {
        requestSignal = signal;
        return new Promise((_, reject) =>
          signal.addEventListener('abort', () => reject(new Error('Hidden')), { once: true }),
        );
      })
      .mockResolvedValueOnce('ready');
    const state = recovery(check);
    await vi.advanceTimersByTimeAsync(0);
    hidden.mockReturnValue(true);
    document.dispatchEvent(new Event('visibilitychange'));
    await vi.advanceTimersByTimeAsync(60000);
    expect(requestSignal?.aborted).toBe(true);
    expect(check).toHaveBeenCalledTimes(1);
    hidden.mockReturnValue(false);
    document.dispatchEvent(new Event('visibilitychange'));
    await state.done;
    expect(state.onready).toHaveBeenCalledOnce();
  });

  it('does not reopen a page after disposal, even if a response arrives late', async () => {
    let finish: ((result: RecoveryResult) => void) | undefined;
    const state = recovery(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    );
    await vi.advanceTimersByTimeAsync(0);
    state.lifetime.abort();
    finish?.('ready');
    await state.done;
    expect(state.onready).not.toHaveBeenCalled();
    expect(state.onexpired).not.toHaveBeenCalled();
  });
});
