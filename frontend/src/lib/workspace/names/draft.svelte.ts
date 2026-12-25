import {
  checkNames,
  countNames,
  formatNames,
  indexNames,
  parseNames,
  presentation,
  type Entry,
  type Group,
} from './names';

/** A revision belongs to the saved list the user actually reviewed. */
export class Draft {
  group!: Group;
  cursor?: { start: number; end: number; top: number; left: number };
  conflict = $state.raw<'reload' | Group>();
  latest = $derived(this.conflict === 'reload' ? undefined : this.conflict);
  failure = $state('');
  // The active input is authoritative. Only convert when the other representation is needed.
  private content = $state.raw<string | string[]>();
  private parsed = $derived(
    typeof this.content === 'string' ? parseNames(this.content) : undefined,
  );
  names = $derived(
    Array.isArray(this.content) ? this.content : (this.parsed?.names ?? this.group.names),
  );
  text = $derived(typeof this.content === 'string' ? this.content : formatNames(this.names));
  spans = $derived(this.parsed?.spans ?? parseNames(this.text).spans);
  syntaxError = $derived(this.parsed?.error);
  dirty = $derived.by(() => {
    if (this.content === undefined) return false;
    const saved = this.group.names;
    return (
      !!this.syntaxError ||
      this.names.length !== saved.length ||
      this.names.some((name, i) => name !== saved[i])
    );
  });
  private saved = $derived(countNames(this.group.names));
  index = $derived(indexNames(this.names, this.dirty ? this.saved : undefined));
  issues = $derived(
    this.syntaxError ? { error: this.syntaxError } : checkNames(this.group, this.names),
  );
  pending = $derived(this.dirty || !!this.conflict);
  ready = $derived(this.dirty && !this.conflict && !this.issues.error);

  constructor(group: Group) {
    this.group = $state.raw(group);
  }

  edit(value: string | string[]) {
    this.cursor = undefined;
    this.content = value;
    this.failure = '';
  }

  refresh(group: Group) {
    if (group.group_id !== this.group.group_id) throw new Error('Received a different name group.');
    const changed =
      group.revision !== this.group.revision || group.source_path !== this.group.source_path;
    if (this.conflict || (this.dirty && changed)) {
      this.conflict = group;
    } else if (changed) {
      this.reset(group);
    } else {
      this.group = { ...group, names: this.group.names };
    }
  }

  keep() {
    if (!this.latest) throw new Error('Load the latest name group before reviewing changes.');
    this.group = this.latest;
    this.conflict = undefined;
    this.failure = '';
  }

  reset(group = this.group) {
    this.cursor = undefined;
    this.group = group;
    this.content = undefined;
    this.conflict = undefined;
    this.failure = '';
  }
}

function groupRow(entry: Entry, draft?: Draft) {
  const details = {
    id: entry.group_id,
    label: entry.label,
    path: entry.source_path,
    ...presentation(entry),
    missing: false,
  };
  if ('load_error' in entry) return { ...details, error: entry.load_error, draft };
  draft?.refresh(entry);
  return { ...details, draft: draft ?? new Draft(entry), error: undefined };
}

/** Keep unsaved text recoverable when a provider disappears or a file cannot be read. */
export function reconcileGroups(
  entries: readonly Entry[],
  previous: readonly ReturnType<typeof groupRow>[] = [],
) {
  const remaining = new Map(previous.map((row) => [row.id, row]));
  const rows = entries.map((entry) => {
    const row = groupRow(entry, remaining.get(entry.group_id)?.draft);
    remaining.delete(entry.group_id);
    return row;
  });
  for (const row of remaining.values()) {
    if (row.draft?.pending)
      rows.push({ ...row, missing: true, error: 'This group is no longer available.' });
  }
  return rows;
}
