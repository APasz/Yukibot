export function togglePin<Code extends string>(
  pins: readonly Code[],
  code: Code,
  position: 'first' | 'last' = 'first',
): Code[] {
  if (pins.includes(code)) return pins.filter((pin) => pin !== code);
  return position === 'first' ? [code, ...pins] : [...pins, code];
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
