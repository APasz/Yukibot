import { untrack } from 'svelte';
import { api, readSignal } from '../../api';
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

  async preview(signal: AbortSignal) {
    const changelog = this.notes;
    if (untrack(() => this.dirty)) await pause(previewDelayMs, signal);
    signal.throwIfAborted();
    return result(
      await api.POST(`${modsPath}/pack/preview`, {
        params: { path: this.path },
        body: { revision: this.revision, changelog, include_automatic: this.automatic },
        signal,
      }),
    );
  }

  resolve(choice: 'shared' | 'local') {
    if (!this.conflict) throw new Error('No shared draft to review.');
    this.saved = this.conflict;
    if (choice === 'shared') this.text = this.saved.changelog;
    this.conflict = undefined;
  }

  private async changedElsewhere(response: Response) {
    // Node publication checks can also return 409. Only ask for review if the draft changed.
    if (response.status !== 409) return false;
    const latest = (await packDetails(this.path, readSignal())).draft;
    if (!latest || latest.revision === this.saved.revision) return false;
    this.conflict = latest;
    return true;
  }

  async save() {
    if (this.conflict) return false;
    if (!this.dirty) return true;
    const reply = await api.PUT(`${modsPath}/pack/draft`, {
      params: { path: this.path },
      body: { revision: this.saved.revision, changelog: this.notes },
    });
    if (await this.changedElsewhere(reply.response)) return false;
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
    if (await this.changedElsewhere(reply.response)) return;
    return result(reply).message;
  }
}
