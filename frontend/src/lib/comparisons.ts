export function togglePin<Code extends string>(
  pins: readonly Code[],
  code: Code,
  position: 'first' | 'last' = 'first',
): Code[] {
  if (pins.includes(code)) return pins.filter((pin) => pin !== code);
  return position === 'first' ? [code, ...pins] : [...pins, code];
}

/** Move between visible row indices, preserving the hidden source's saved position. */
export function movePin<Code extends string>(
  pins: readonly Code[],
  from: number,
  to: number,
  source?: Code,
): Code[] {
  const next = pins.filter((pin) => pin !== source);
  if (next[from] === undefined || next[to] === undefined)
    throw new RangeError('Both rows must be visible pins.');
  next.splice(to, 0, ...next.splice(from, 1));
  if (source !== undefined) {
    const hidden = pins.indexOf(source);
    if (hidden !== -1) next.splice(hidden, 0, source);
  }
  return next;
}

/** The source keeps its place in the saved order while hidden from the comparison. */
export function comparisonTargets<T extends { code: string }>(
  options: readonly T[],
  source: T['code'],
  pins: readonly T['code'][],
): T[] {
  return pinnedFirst(options, pins, (item) => item.code, source);
}

/** Keep the saved pin order, then the original order of all other options. */
export function pinnedFirst<T, Code extends string>(
  options: readonly T[],
  pins: readonly Code[],
  key: (item: T) => Code,
  exclude?: Code,
): T[] {
  if (!pins.length) return options.filter((item) => key(item) !== exclude);
  const byCode = new Map(options.map((item) => [key(item), item]));
  const targets: T[] = [];
  for (const code of pins) {
    const option = byCode.get(code);
    if (!option) throw new Error('Unknown pinned option ' + code);
    if (code !== exclude) targets.push(option);
    byCode.delete(code);
  }
  if (exclude !== undefined) byCode.delete(exclude);
  for (const option of byCode.values()) targets.push(option);
  return targets;
}
