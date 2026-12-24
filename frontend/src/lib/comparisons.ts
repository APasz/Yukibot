export function togglePin<Code extends string>(pins: readonly Code[], code: Code): Code[] {
  return pins.includes(code) ? pins.filter((pin) => pin !== code) : [code, ...pins];
}

/** The source keeps its place in the saved order while hidden from the comparison. */
export function comparisonTargets<T extends { code: string }>(
  options: readonly T[],
  source: T['code'],
  pins: readonly T['code'][],
): T[] {
  if (!pins.length) return options.filter((item) => item.code !== source);
  const byCode = new Map(options.map((item) => [item.code, item]));
  const targets: T[] = [];
  for (const code of pins) {
    const option = byCode.get(code);
    if (!option) throw new Error('Unknown pinned option ' + code);
    if (code !== source) targets.push(option);
    byCode.delete(code);
  }
  byCode.delete(source);
  for (const option of byCode.values()) targets.push(option);
  return targets;
}
