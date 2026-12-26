import type { Schema } from './catalogue';
import type { Preview, Provider } from './metadata';

/** One draft controls both Properties sections and the dialog's Save action. */
export class LauncherDraft {
  preview = $state.raw<Preview>();
  mode = $state<Schema['LauncherLookupMode']>('inspect');
  manual = $state<Provider>();
  pending = $state(false);
  expired = $state(false);
  blocked = $derived(this.pending || !!this.manual || this.expired);
  // A page search only changes editable project links. It needs no file token.
  previewId = $derived(this.mode === 'pages' ? undefined : this.preview?.preview_id);
}
