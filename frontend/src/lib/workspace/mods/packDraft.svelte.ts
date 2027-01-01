import { untrack } from 'svelte';
import { api } from '../../api';
import { pause } from '../../async';
import { modsPath, type InstancePath } from '../api';
import { result } from '../requests';
import type { Schema } from './catalogue';

type Draft = Schema['ModPackDraft'];
const previewDelayMs = 600;

export async function packDetails(path: InstancePath, signal: AbortSignal) {
  return result(await api.GET(`${modsPath}/pack`, { params: { path }, signal }));
}

/** Keep the shared draft revision independent of the catalogue under review. */
export class PackDraft {
  saved: Draft;
  text = $state('');
  automatic = $state(true);
  conflict = $state.raw<Draft>();
  notes = $derived(this.text.trim());
  length = $derived(Array.from(this.notes).length);

  constructor(
    private readonly path: InstancePath,
    private readonly revision: string,
    saved: Draft,
    readonly limit: number,
  ) {
    this.saved = $state.raw(saved);
    this.text = saved.changelog;
  }

  get dirty() {
    return this.notes !== this.saved.changelog;
  }

  get tooLong() {
    return this.length > this.limit;
  }

  async preview(signal: AbortSignal, onstale: () => void) {
    const changelog = this.automatic ? this.notes : '';
    if (this.automatic && untrack(() => this.dirty)) await pause(previewDelayMs, signal);
    signal.throwIfAborted();
    const reply = await api.POST(`${modsPath}/pack/preview`, {
      params: { path: this.path },
      body: { revision: this.revision, changelog, include_automatic: this.automatic },
      signal,
    });
    signal.throwIfAborted();
    if (reply.response.status === 412) {
      onstale();
      return null;
    }
    return result(reply);
  }

  resolve(choice: 'shared' | 'local') {
    if (!this.conflict) throw new Error('No shared draft to review.');
    this.saved = this.conflict;
    if (choice === 'shared') this.text = this.saved.changelog;
    this.conflict = undefined;
  }

  private changedElsewhere(reply: {
    response: Response;
    error?: Schema['ModPackConflict'] | Schema['HTTPValidationError'];
  }) {
    const detail = reply.error?.detail;
    if (
      reply.response.status !== 409 ||
      !detail ||
      typeof detail !== 'object' ||
      !('changelog' in detail)
    )
      return false;
    this.conflict = detail;
    return true;
  }

  async save() {
    if (this.conflict) return false;
    if (!this.dirty) return true;
    const reply = await api.PUT(`${modsPath}/pack/draft`, {
      params: { path: this.path },
      body: { revision: this.saved.revision, changelog: this.notes },
    });
    if (this.changedElsewhere(reply)) return false;
    this.saved = result(reply);
    this.text = this.saved.changelog;
    return true;
  }

  async publish() {
    if (!(await this.save())) return;
    const reply = await api.POST(`${modsPath}/publish`, {
      params: { path: this.path },
      body: {
        revision: this.revision,
        draft_revision: this.saved.revision,
        include_automatic: this.automatic,
      },
    });
    if (this.changedElsewhere(reply)) return;
    return result(reply).message;
  }
}
