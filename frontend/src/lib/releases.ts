export type ReleaseKind = 'stable' | 'experimental' | 'pinned' | 'named';
type Branch = { branch_id: string; label: string };

export function branchKind(branch: Branch): ReleaseKind {
  const id = branch.branch_id.toLowerCase();
  if (id === 'public' || /^(?:latest[_-])?stable$/.test(id)) return 'stable';
  if (/^(?:temporary_|version_)?(?:v|a|alpha)?\d+(?:[._]\d+)+(?:[._-].*)?$/.test(id))
    return 'pinned';
  if (/(?:^|[\s_-])(experimental|beta|unstable|preview)(?:$|[\s_-])/i.test(`${id} ${branch.label}`))
    return 'experimental';
  return 'named';
}

export function orderedBranches<T extends Branch>(branches: readonly T[]): T[] {
  const stable: T[] = [];
  const experimental: T[] = [];
  const other: T[] = [];
  for (const branch of branches) {
    const kind = branchKind(branch);
    if (kind === 'stable') stable.push(branch);
    else if (kind === 'experimental') experimental.push(branch);
    else other.push(branch);
  }
  return [...stable, ...experimental, ...other];
}
