import type { components } from '../../../generated/api';
import { api, errorMessage } from '../../api';
import { resource } from '../../resource.svelte';
import { consolePath, sandboxPath, type InstancePath } from '../api';
import { result } from '../requests';

const pollInterval = 1000;
const replyTimeout = 15_000;

/** The console acknowledges delivery before the node persists the complete reply. */
export function sandboxCapture(path: InstancePath, enabled: () => boolean, ready: () => boolean) {
  const listing = resource('Sandbox', enabled, read);
  let sending = $state(false);
  let waiting = $state.raw<{ previous?: string; deadline: number }>();
  let error = $state('');
  const busy = $derived(sending || !!waiting);
  const command = $derived(listing.data?.refresh);
  const canRefresh = $derived(
    !!command && enabled() && ready() && !busy && !listing.loading && !listing.failed,
  );

  async function read(signal: AbortSignal): Promise<components['schemas']['WorkspaceSandbox']> {
    const next = result(await api.GET(sandboxPath, { params: { path }, signal }));
    signal.throwIfAborted();
    // Rechecking the same capture must not rebuild the table or lose keyboard focus.
    const previous = listing.data?.snapshot;
    if (previous && previous.generated_at === next.snapshot?.generated_at) next.snapshot = previous;
    else if (next.snapshot) error = '';
    return next;
  }

  async function refresh() {
    if (!command || !canRefresh) return;
    const previous = listing.data?.snapshot?.generated_at;
    sending = true;
    error = '';
    try {
      const response = result(
        await api.POST(consolePath, {
          params: { path },
          body: command,
          signal: AbortSignal.timeout(replyTimeout),
        }),
      );
      if (!response.success) {
        error = response.summary;
        return;
      }
      waiting = { previous, deadline: performance.now() + replyTimeout };
    } catch (reason) {
      error = errorMessage(reason);
    } finally {
      sending = false;
    }
  }

  $effect(() => {
    if (!waiting || !enabled() || listing.loading) return;
    const current = listing.data?.snapshot?.generated_at;
    if (listing.failed || (current && current !== waiting.previous)) {
      waiting = undefined;
      return;
    }
    const remaining = waiting.deadline - performance.now();
    if (!ready() || remaining <= 0) {
      error = 'No new capture received. Check the console before retrying.';
      waiting = undefined;
      return;
    }
    const timer = window.setTimeout(listing.reload, Math.min(remaining, pollInterval));
    return () => clearTimeout(timer);
  });

  return {
    listing,
    get error() {
      return error;
    },
    get busy() {
      return busy;
    },
    get canRefresh() {
      return canRefresh;
    },
    refresh,
  };
}
