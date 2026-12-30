import { afterEach, beforeEach, vi } from 'vitest';

export function stubEventSources() {
  const streams: Stream[] = [];
  class Stream extends EventTarget {
    close = vi.fn();
    onerror?: () => void;

    constructor() {
      super();
      streams.push(this);
    }

    snapshot(data: string) {
      this.dispatchEvent(new MessageEvent('snapshot', { data }));
    }
  }

  beforeEach(() => {
    vi.stubGlobal('EventSource', Stream);
  });

  afterEach(() => {
    streams.length = 0;
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });
  return streams;
}
