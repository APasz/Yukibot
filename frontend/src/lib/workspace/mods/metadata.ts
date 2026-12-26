import type { Row, Schema } from './catalogue';

export type Job = Schema['MetadataJobStatus'];
export type Preview = Schema['LauncherPreview'];
export type Provider = Schema['Provider'];
export type FileLinks = Schema['LauncherProviderUrls'];
export type Match = Schema['MetadataMatch'];

const launchers = {
  MODRINTH: { label: 'Modrinth', field: 'modrinth' },
  CURSEFORGE: { label: 'CurseForge', field: 'curseforge' },
} as const satisfies Partial<Record<Provider, { label: string; field: keyof FileLinks }>>;

export function launcher(provider: Provider) {
  if (!Object.hasOwn(launchers, provider))
    throw new Error(`Unsupported launcher provider: ${provider}`);
  return launchers[provider as keyof typeof launchers];
}

export function editableMetadata(row: Row) {
  return (
    row.source === 'local' &&
    row.mod_type !== 'builtin' &&
    row.mod_type !== 'yukibot' &&
    row.actions.includes('update_properties')
  );
}

export function inProgress(job?: Job | null) {
  return job?.state === 'running' || job?.state === 'cancel_requested';
}

export function matchingEntries(entries: Match[], query: string, status: Match['status'] | 'all') {
  const term = query.trim().toLowerCase();
  if (!term && status === 'all') return entries;
  return entries.filter(
    (entry) =>
      (status === 'all' || entry.status === status) &&
      (!term ||
        entry.name.toLowerCase().includes(term) ||
        entry.friendly.toLowerCase().includes(term)),
  );
}

export function onExpiry(expires: string, expire: () => void) {
  const remaining = Date.parse(expires) - Date.now();
  if (remaining <= 0) return expire();
  const timer = setTimeout(expire, remaining);
  return () => clearTimeout(timer);
}

export type FileChoice =
  | { provider: Provider; url: string | null }
  | { provider: 'CURSEFORGE'; reference: Schema['CurseForgeFileReference'] };

export function fileReference(links: FileLinks, provider: Provider) {
  const url = links[launcher(provider).field];
  const ids = provider === 'CURSEFORGE' && links.curseforge_reference;
  return url || (ids && `Project ${ids.project_id} · File ${ids.file_id}`) || null;
}

/** Rebuild a draft for a fresh lookup, including when its original token expired. */
export function fileChanges(
  preview: Preview,
  providers: Provider[],
  choice?: FileChoice | Schema['ModPageCandidate'],
  refreshSaved = false,
) {
  const launcher_urls: FileLinks = {};
  const clear: Provider[] = [];
  for (const provider of providers) {
    const { field } = launcher(provider);
    if (choice?.provider === provider) {
      if ('page' in choice) continue;
      if ('reference' in choice) launcher_urls.curseforge_reference = choice.reference;
      else if (choice.url === null) clear.push(provider);
      else launcher_urls[field] = choice.url;
    } else if (preview.clear.includes(provider)) clear.push(provider);
    else if (
      (refreshSaved &&
        fileReference(preview.proposed, provider) &&
        !preview.provider_errors.some((issue) => issue.provider === provider)) ||
      fileReference(preview.proposed, provider) !== fileReference(preview.current, provider)
    ) {
      launcher_urls[field] = preview.proposed[field];
      if (provider === 'CURSEFORGE')
        launcher_urls.curseforge_reference = preview.proposed.curseforge_reference;
    }
  }
  return { launcher_urls, clear };
}

/** Only recheck gaps when extending an unexpired review. */
export function missingFiles(preview: Preview, providers: Provider[]) {
  return providers.filter(
    (provider) => !preview.clear.includes(provider) && !fileReference(preview.proposed, provider),
  );
}

/** The node only returns candidates and suggestions for the requested providers. */
export function retainChoices(next: Preview, previous: Preview, changed: Provider[]): Preview {
  const unchanged = (group: { provider: Provider }) => !changed.includes(group.provider);
  function merge<T extends { provider: Provider }>(prior?: T[], current?: T[]) {
    const groups = [...(prior?.filter(unchanged) ?? []), ...(current ?? [])];
    return groups.length ? { providers: groups } : null;
  }
  const keepSuggestion =
    !next.suggestion_provider &&
    previous.suggestion_provider &&
    !changed.includes(previous.suggestion_provider);
  return {
    ...next,
    pages: merge(previous.pages?.providers, next.pages?.providers),
    files: merge(previous.files?.providers, next.files?.providers),
    provider_errors: [...previous.provider_errors.filter(unchanged), ...next.provider_errors],
    suggested_mod_type: keepSuggestion ? previous.suggested_mod_type : next.suggested_mod_type,
    suggestion_provider: keepSuggestion ? previous.suggestion_provider : next.suggestion_provider,
  };
}
