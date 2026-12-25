import { Text } from '@codemirror/state';
import type { Document, FileRef } from './catalogue';

export function parseText(text: string) {
  return Text.of(text.split(/\r\n?|\n/));
}

/** The saved text and its opaque revision always move together, including after a world switch. */
export class Draft {
  readonly file: FileRef;
  document = $state.raw<Document>();
  private source = $derived(this.document?.content ?? '');
  original = $derived(parseText(this.source));
  text = $state.raw(Text.empty);
  conflict = $state(false);
  changed = $derived(!this.document || !this.text.eq(this.original));
  pending = $derived(this.changed || this.conflict);

  constructor(file: FileRef, document?: Document) {
    this.file = file;
    if (file.entry?.id !== document?.file.id) throw new Error('Received a different config file.');
    this.document = document;
    this.text = this.original;
  }

  /** Refresh metadata without implicitly approving a new destination for an unsaved draft. */
  refresh(latest: Document) {
    if (!this.document || latest.file.id !== this.document.file.id)
      throw new Error('Received a different config file.');
    const keep = this.pending;
    if (keep && this.document.revision !== latest.revision) this.conflict = true;
    this.document = latest;
    if (!keep) this.text = this.original;
  }

  content() {
    const separator = this.source.match(/\r\n?|\n/)?.[0] ?? '\n';
    return this.text.sliceString(0, this.text.length, separator);
  }
}
