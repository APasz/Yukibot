import { api, ApiError } from '../../api';
import { modsPath, type InstancePath } from '../api';
import { multipartUpload, previewGone, result } from '../requests';
import type { Schema } from './catalogue';
import type { WorkshopEdit } from './workshop';

export type Run = (
  request: () => Promise<string | void>,
  options?: { pending?: () => boolean; refresh?: boolean; draftOnly?: boolean },
) => Promise<void>;

export async function saveWorkshop(path: InstancePath, body: WorkshopEdit) {
  try {
    return result(await api.PUT(`${modsPath}/workshop`, { params: { path }, body })).message;
  } catch (cause) {
    // The API validates a union. Only show the error for the submitted field.
    if (cause instanceof ApiError && cause.status === 422) {
      const issue = cause.issues.find(
        ({ path, type }) =>
          type !== 'extra_forbidden' &&
          path.some((key) => key !== 'revision' && Object.hasOwn(body, key)),
      );
      if (issue) throw new ApiError(cause.status, issue.message);
    }
    throw cause;
  }
}

export async function uploadMods(
  path: InstancePath,
  files: readonly File[],
  {
    inspect,
    placement = 'server_enabled',
    signal,
  }: { inspect: boolean; placement?: Schema['ModPlacement']; signal?: AbortSignal },
) {
  return result(
    await api.POST(`${modsPath}/upload`, {
      params: { path, query: { inspect, placement } },
      signal,
      ...multipartUpload(files),
    }),
  );
}

export async function discardUpload(path: InstancePath, upload_id: string) {
  const reply = await api.POST(`${modsPath}/upload/{upload_id}/discard`, {
    params: { path: { ...path, upload_id } },
  });
  if (!previewGone(reply.response)) result(reply);
}

export function releaseUpload(path: InstancePath, upload_id: string) {
  void discardUpload(path, upload_id).catch((cause) =>
    console.warn('Upload will expire on the node.', cause),
  );
}

function filename(header: string | null) {
  const encoded = header?.match(/filename\*=UTF-8''([^;]+)/i)?.[1];
  return (
    (encoded ? decodeURIComponent(encoded) : header?.match(/filename="?([^";]+)/i)?.[1])?.replace(
      /[\\/]/g,
      '_',
    ) || 'mods.zip'
  );
}

/** Stream into a browser-managed Blob, with at most one retry against the same archive. */
export async function readArchive(
  first: Response,
  resume: (headers: HeadersInit) => Promise<Response>,
) {
  if (
    first.status !== 200 ||
    !first.body ||
    !/^attachment\b/i.test(first.headers.get('content-disposition') ?? '')
  ) {
    await first.body?.cancel();
    throw new Error('Expected a mod archive.');
  }

  const tag = first.headers.get('etag');
  let length = Number(first.headers.get('content-length'));
  let reader = first.body.getReader();
  let received = 0;
  let resumed = false;
  const stream = new ReadableStream<Uint8Array>({
    async pull(controller) {
      for (;;) {
        try {
          const part = await reader.read();
          if (part.done) {
            if (!received || (length && received !== length))
              throw new Error('Incomplete mod download.');
            controller.close();
          } else {
            received += part.value.byteLength;
            controller.enqueue(part.value);
          }
          return;
        } catch (error) {
          if (resumed || !tag?.startsWith('"') || !received || (length && received >= length))
            throw error;
          resumed = true;
          const transfer = first.headers.get('x-transfer-id');
          const next = await resume({
            Range: `bytes=${received}-`,
            'If-Range': tag,
            ...(transfer ? { 'X-Transfer-Id': transfer } : {}),
          });
          const range = next.headers.get('content-range') ?? '';
          const total = length || Number(range.split('/')[1]);
          if (
            next.status !== 206 ||
            !next.body ||
            next.headers.get('etag') !== tag ||
            !Number.isSafeInteger(total) ||
            total <= received ||
            range !== `bytes ${received}-${total - 1}/${total}`
          ) {
            await next.body?.cancel();
            throw new ApiError(
              412,
              'The archive changed. Review the selection and download again.',
            );
          }
          length = total;
          reader = next.body.getReader();
        }
      }
    },
    cancel() {
      return reader.cancel();
    },
  });
  return new Response(stream).blob();
}

export async function download(path: InstancePath, selection: Schema['ModSelection']) {
  async function open(headers?: HeadersInit) {
    const reply = await api.POST(`${modsPath}/archive`, {
      params: { path },
      body: selection,
      headers,
      parseAs: 'stream',
    });
    result(reply);
    return reply.response;
  }
  const first = await open();
  const blob = await readArchive(first, open);
  const a = document.createElement('a');
  a.download = filename(first.headers.get('content-disposition'));
  const url = URL.createObjectURL(blob);
  a.href = url;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 60_000);
}
