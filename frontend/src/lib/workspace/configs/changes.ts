import { Chunk } from '@codemirror/merge';
import { StateField, Text, type ChangeSpec } from '@codemirror/state';
import { GutterMarker, gutter } from '@codemirror/view';

// Bound diff work for large rewrites and very long minified configs.
export const diffConfig = { scanLimit: 500, timeout: 80 };

const modified = new (class extends GutterMarker {
  elementClass = 'cm-modified';
})();

export function changeGutter(original: Text) {
  const diff = StateField.define<readonly Chunk[]>({
    create: ({ doc }) => (original === doc ? [] : Chunk.build(original, doc, diffConfig)),
    update: (chunks, tr) =>
      tr.docChanged ? Chunk.updateB(chunks, original, tr.newDoc, tr.changes, diffConfig) : chunks,
  });
  // A full-file paste can change hundreds of thousands of lines. Only mark visible lines.
  return [
    diff,
    gutter({
      class: 'cm-changeGutter',
      lineMarkerChange: (update) => update.docChanged,
      lineMarker(view, line) {
        const chunks = view.state.field(diff);
        let low = 0,
          high = chunks.length;
        while (low < high) {
          const middle = (low + high) >>> 1;
          const chunk = chunks[middle]!;
          if (line.from < chunk.fromB) high = middle;
          else if (line.from >= chunk.toB && line.from !== chunk.fromB) low = middle + 1;
          else return modified;
        }
        return null;
      },
    }),
  ];
}

export interface Edit {
  before?: string;
  after?: string;
  savedLine: number;
  line: number;
}

interface Lines {
  first: number;
  count: number;
}

function lines(doc: Text, start: number, end: number): Lines {
  const first = doc.lineAt(start).number;
  return { first, count: start === end ? 0 : doc.lineAt(end - 1).number - first + 1 };
}

/** Index runs of changed lines. Only materialise the visible page, even for a whole-file paste. */
export function changes(original: Text, draft: Text) {
  const runs: { a: Lines; b: Lines; offset: number; count: number }[] = [];
  let length = 0;
  for (const chunk of Chunk.build(original, draft, diffConfig)) {
    // CodeMirror can anchor an insertion or deletion on the preceding newline.
    // Use its exact offsets then, so the final empty line also appears in review.
    const last = chunk.changes.at(-1)!;
    const anchored = last.toA < 0 || last.toB < 0;
    const a = lines(original, chunk.fromA, anchored ? chunk.fromA + last.toA + 1 : chunk.toA);
    const b = lines(draft, chunk.fromB, anchored ? chunk.fromB + last.toB + 1 : chunk.toB);
    let offset = 0;
    function add(end: number) {
      if (end <= offset) return;
      const count = end - offset;
      runs.push({ a, b, offset, count });
      length += count;
    }

    // A diff hunk may include identical context lines. Skip those without
    // walking the unpaired tail of a large insertion or deletion.
    const paired = Math.min(a.count, b.count);
    if (paired) {
      const before = original.iterLines(a.first);
      const after = draft.iterLines(b.first);
      for (let i = 0; i < paired; i++) {
        if (before.next().value !== after.next().value) continue;
        add(i);
        offset = i + 1;
      }
    }
    add(Math.max(a.count, b.count));
  }

  function page(start: number, limit: number): Edit[] {
    if (start < 0 || limit < 0) throw new RangeError('Invalid review page.');
    if (!limit) return [];
    const rows: Edit[] = [];
    for (const { a, b, offset, count } of runs) {
      for (let i = offset + start; i < offset + count; i++) {
        const savedLine = a.first + i;
        const line = b.first + Math.min(i, b.count);
        rows.push({
          savedLine,
          line,
          before: i < a.count ? original.line(savedLine).text : undefined,
          after: i < b.count ? draft.line(line).text : undefined,
        });
        if (rows.length === limit) return rows;
      }
      start = Math.max(0, start - count);
    }
    return rows;
  }
  return { length, page };
}

/** Apply a single editor transaction, preserving the rest of the document and its selection. */
export function restoreLine(text: Text, edit: Edit): ChangeSpec {
  if (edit.line > text.lines && edit.before !== undefined)
    return { from: text.length, insert: Text.of(['', edit.before]) };
  const { from, to } = text.line(edit.line);
  if (edit.before === undefined) {
    return to < text.length ? { from, to: to + 1 } : { from: Math.max(0, from - 1), to };
  }
  if (edit.after === undefined) return { from, insert: Text.of([edit.before, '']) };
  return { from, to, insert: edit.before };
}
