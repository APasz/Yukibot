import { api } from '../../api';
import { modsPath, type InstancePath } from '../api';
import { result } from '../requests';
import type { Schema } from './catalogue';

type Draft = Schema['ModPackDraft'];

/** Keep the shared draft revision independent of the catalogue under review. */
export class PackDraft {
  saved: Draft;
  text = $state('');
  automatic = $state(true);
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

  async save() {
    if (!this.dirty) return;
    this.saved = result(
      await api.PUT(`${modsPath}/pack/draft`, {
        params: { path: this.path },
        body: { revision: this.saved.revision, changelog: this.notes },
      }),
    );
    this.text = this.saved.changelog;
  }

  async publish() {
    await this.save();
    return result(
      await api.POST(`${modsPath}/publish`, {
        params: { path: this.path },
        body: {
          revision: this.revision,
          draft_revision: this.saved.revision,
          include_automatic: this.automatic,
        },
      }),
    ).message;
  }
}
