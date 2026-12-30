import { expect, it } from 'vitest';
import { hiddenPatterns } from './hidden-glyphs';

it('changes one position per quartet and visits all eight positions in four sweeps', () => {
  const patterns = hiddenPatterns();
  let current = patterns.next().value;
  let last: number[] = [];
  for (let round = 0; round < 8; round++) {
    const seen = new Set<number>();
    for (let pass = 0; pass < 4; pass++) {
      const next = patterns.next().value;
      expect(next).toHaveLength(8);
      const changed = next.flatMap((phase, i) => (phase !== current[i] ? [i] : []));
      expect(changed.filter((i) => i < 4)).toHaveLength(1);
      expect(changed.filter((i) => i >= 4)).toHaveLength(1);
      for (const i of changed) {
        expect(last).not.toContain(i);
        seen.add(i);
      }
      last = changed;
      current = next;
    }
    expect(seen.size).toBe(8);
  }
});
