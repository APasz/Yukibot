// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest';
import { waitForVisible } from './async';

afterEach(() => vi.restoreAllMocks());

describe('waiting for a visible tab', () => {
  it('does not wait when the document is visible', async () => {
    vi.spyOn(document, 'hidden', 'get').mockReturnValue(false);
    await waitForVisible(new AbortController().signal);
  });

  it('waits through hidden visibility events and resumes when visible', async () => {
    const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(true);
    const resumed = vi.fn();
    const waiting = waitForVisible(new AbortController().signal).then(resumed);
    document.dispatchEvent(new Event('visibilitychange'));
    await Promise.resolve();
    expect(resumed).not.toHaveBeenCalled();
    hidden.mockReturnValue(false);
    document.dispatchEvent(new Event('visibilitychange'));
    await waiting;
    expect(resumed).toHaveBeenCalledOnce();
  });

  it('can be cancelled while the document is hidden', async () => {
    vi.spyOn(document, 'hidden', 'get').mockReturnValue(true);
    const controller = new AbortController();
    const waiting = waitForVisible(controller.signal);
    controller.abort();
    await waiting;
    await waitForVisible(controller.signal);
  });
});
