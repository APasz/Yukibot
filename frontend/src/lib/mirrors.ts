import type { components, operations } from '../generated/api';
import { api, requireData } from './api';

export type Mirror = components['schemas']['MirrorView'];
export type MirrorConfiguration = components['schemas']['MirrorsConfiguration'];
export type MirrorResult = components['schemas']['MirrorMutationResult'];
export type MirrorReferences = components['schemas']['MirrorReferences'];
export type GitSource = components['schemas']['GitMirrorRequest']['source'];
export type ReferenceOption = components['schemas']['GitReferenceOption'];
export type MirrorSetup = components['schemas']['MirrorSetup'];
export type MirrorAction = components['schemas']['MirrorAction']['action'];
export type MirrorDraft = Pick<
  components['schemas']['GitMirrorRequest'],
  'project_id' | 'display_name' | 'publish_root'
>;
export type TrackingMode = GitSource['tracking_mode'];
export type MirrorUploadQuery = operations['upload_mirror']['parameters']['query'];
export type MirrorNotice = { error: boolean; text: string };
export type MirrorPanel =
  | { kind: 'git' }
  | { kind: 'upload' }
  | { kind: 'branch'; project: Mirror }
  | { kind: 'setup'; project: Mirror }
  | { kind: 'disable'; project: Mirror };

export function emptyMirrorDraft(): MirrorDraft {
  return { project_id: '', display_name: '', publish_root: '' };
}

export function referenceOptions(
  options: readonly ReferenceOption[],
  source: GitSource,
): ReferenceOption[] {
  return options.some((option) => option.ref === source.ref)
    ? [...options]
    : [
        { tracking_mode: source.tracking_mode, ref: source.ref, summary: 'Selected reference' },
        ...options,
      ];
}

export function referenceLabel(option: ReferenceOption): string {
  const reference = option.tracking_mode === 'pinned_commit' ? option.ref.slice(0, 12) : option.ref;
  return option.summary ? `${reference} · ${option.summary}` : reference;
}

const localTime = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' });
const detailedTime = new Intl.DateTimeFormat(undefined, { dateStyle: 'full', timeStyle: 'long' });

export function mirrorTimestamp(timestamp: string): { text: string; title: string } {
  const instant = new Date(timestamp);
  return {
    text: localTime.format(instant),
    title: `Local: ${detailedTime.format(instant)}\nUTC: ${instant.toISOString()}`,
  };
}

export function mirrorData<T>(result: { data?: T; error?: unknown; response: Response }): T {
  const error = result.error;
  const detail =
    error && typeof error === 'object' && 'detail' in error && typeof error.detail === 'string'
      ? error.detail
      : undefined;
  return requireData(result, {
    413: detail ?? 'This ZIP archive exceeds the upload limit.',
    422: detail ?? 'Check the mirror settings and try again.',
    ...(detail ? { [result.response.status]: detail } : {}),
  });
}

export async function uploadMirror(file: File, fields: MirrorUploadQuery): Promise<MirrorResult> {
  return mirrorData(
    await api.POST('/api/mirrors/upload', {
      params: { query: fields },
      headers: { 'Content-Type': 'application/zip' },
      // OpenAPI represents binary bodies as strings; send the File without buffering it.
      body: '',
      bodySerializer: () => file,
    }),
  );
}
