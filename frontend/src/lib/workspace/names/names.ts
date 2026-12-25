import type { components } from '../../../generated/api';
import type { IconName } from '../../Icon.svelte';

type Schemas = components['schemas'];
export type Group = Schemas['NameGroup'];
export type Entry = Schemas['NameGroupEntry'];
export type Order = 'original' | 'ascending' | 'descending' | 'duplicates';

// Only the artwork is provider-specific. Unknown pools use the same editor and rules.
const artwork: Readonly<Record<string, { icon: IconName; color: string }>> = {
  'villagernames:custom': { icon: 'players', color: 'var(--mod-positive)' },
  'eko:custom': { icon: 'paw', color: 'var(--mod-info)' },
  'rebirth:RandomNamesGroup1': { icon: 'skull', color: 'var(--mod-accent-text)' },
  'rebirth:RandomNamesGroup2': { icon: 'claw', color: 'var(--mod-info)' },
  'rebirth:RandomNamesGroup3': { icon: 'radiation', color: 'var(--mod-positive)' },
  'rebirth:RandomNamesGroup4': { icon: 'crown', color: 'var(--mod-warning)' },
};

export function presentation({ group_id, label }: Entry) {
  const divider = label.indexOf(' · ');
  const decoration = Object.hasOwn(artwork, group_id) ? artwork[group_id] : undefined;
  return {
    provider: divider < 0 ? '' : label.slice(0, divider),
    title: divider < 0 ? label : label.slice(divider + 3),
    icon: decoration?.icon ?? 'tag',
    color: decoration?.color ?? 'var(--mod-accent-text)',
  } as const;
}

export function formatNames(names: readonly string[]) {
  return names
    .map((name) => (/[",]/.test(name) ? '"' + name.replaceAll('"', '""') + '"' : name))
    .join('\n');
}

export type Span = { start: number; end: number; line: number };
type Parsed = { names: string[]; spans: Span[]; error?: string };

const lineBreak = /[\r\n\u2028\u2029]/;
const space = /[\p{White_Space}\u001c-\u001f]/u;
const invalid = /[\p{Cc}\p{Cs}\u2028\u2029]/u;
const invalidName = 'Remove control characters, line breaks or invalid Unicode from the name.';

// Match the native reader's whitespace, including preserving a literal U+FEFF.
export function trimName(text: string) {
  let start = 0,
    end = text.length;
  while (start < end && space.test(text[start]!)) start++;
  while (end > start && space.test(text[end - 1]!)) end--;
  return text.slice(start, end);
}

/** Parse once per edit. The spans use the same UTF-16 offsets as the textarea. */
export function parseNames(text: string): Parsed {
  const names: string[] = [];
  const spans: Span[] = [];
  const delimiter = new RegExp(',|' + lineBreak.source, 'g');
  let pos = 0,
    line = 1;
  const fail = (message: string): Parsed => ({
    names: [],
    spans: [],
    error: 'Line ' + line + ' · ' + message,
  });
  while (pos < text.length) {
    const char = text[pos]!;
    if (char === ',' || space.test(char)) {
      // Unicode separators delimit names but do not start a new textarea row.
      if (char === '\r' || (char === '\n' && text[pos - 1] !== '\r')) line++;
      pos++;
      continue;
    }
    const start = pos;
    let name: string;
    let end: number;
    if (char === '"') {
      pos++;
      while (true) {
        const quote = text.indexOf('"', pos);
        if (quote < 0) return fail('Missing closing quote.');
        pos = quote + 1;
        if (text[pos] !== '"') break;
        pos++;
      }
      const value = text.slice(start + 1, pos - 1);
      if (lineBreak.test(value)) return fail('A quoted name must fit on one line.');
      name = trimName(value.replaceAll('""', '"'));
      end = pos;
      while (pos < text.length && space.test(text[pos]!) && !lineBreak.test(text[pos]!)) pos++;
      if (pos < text.length && text[pos] !== ',' && !lineBreak.test(text[pos]!))
        return fail('Use a comma or a new line after the closing quote.');
    } else {
      delimiter.lastIndex = pos;
      pos = delimiter.test(text) ? delimiter.lastIndex - 1 : text.length;
      name = trimName(text.slice(start, pos));
      end = start + name.length;
    }
    if (!name) continue;
    if (invalid.test(name)) return fail(invalidName);
    names.push(name);
    spans.push({ start, end, line });
  }
  return { names, spans };
}

/** The textarea counts physical lines even when the draft cannot be parsed. */
export function lineCount(text: string) {
  let lines = 1;
  for (let pos = text.indexOf('\n'); pos >= 0; pos = text.indexOf('\n', pos + 1)) lines++;
  return lines;
}

/** Leave normalization to the node. Only flag values that cannot be saved. */
export function checkNames(group: Group, names: readonly string[]) {
  if (!group.allow_empty && !names.length)
    return { error: 'Keep at least one name in this group.' };
  let convertsCommas = false;
  for (const original of names) {
    if (invalid.test(original)) return { error: invalidName };
    let name = original;
    if (!group.supports_commas && name.includes(',')) {
      convertsCommas = true;
      name = trimName(name.split(',').map(trimName).join(' '));
      if (!name) return { error: 'A name cannot consist only of commas.' };
    }
    if (group.comment_prefix && name.startsWith(group.comment_prefix))
      return { error: 'Names starting with ' + group.comment_prefix + ' are treated as comments.' };
    for (const char of group.forbidden_characters) {
      if (name.includes(char))
        return { error: 'A name contains a character forbidden by this file.' };
    }
  }
  return convertsCommas ? { warning: 'Commas within a name become spaces on save.' } : {};
}

export function countNames(names: readonly string[]) {
  const counts = new Map<string, number>();
  for (const name of names) counts.set(name, (counts.get(name) ?? 0) + 1);
  return { counts, total: names.length };
}

/** Keep individual positions for repeated names, including additions beyond the saved count. */
export function indexNames(names: readonly string[], saved?: ReturnType<typeof countNames>) {
  const positions = new Map<string, number[]>();
  const added = new Set<number>();
  names.forEach((name, index) => {
    const matches = positions.get(name);
    if (saved && (matches?.length ?? 0) >= (saved.counts.get(name) ?? 0)) added.add(index);
    if (matches) matches.push(index);
    else positions.set(name, [index]);
  });
  return { positions, added, removed: saved ? saved.total + added.size - names.length : 0 };
}

const collator = new Intl.Collator(undefined, { sensitivity: 'accent' });
export function orderedIndices(
  names: readonly string[],
  positions: ReadonlyMap<string, number[]>,
  order: Order,
  unique: boolean,
) {
  const indices: number[] = [];
  if (unique) {
    for (const matches of positions.values())
      if (order !== 'duplicates' || matches.length > 1) indices.push(matches[0]!);
  } else {
    names.forEach((name, i) => {
      if (order !== 'duplicates' || positions.get(name)!.length > 1) indices.push(i);
    });
  }
  if (order === 'ascending' || order === 'descending') {
    const direction = order === 'ascending' ? 1 : -1;
    indices.sort((a, b) => direction * collator.compare(names[a]!, names[b]!));
  }
  return indices;
}
