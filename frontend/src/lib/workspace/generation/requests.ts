import { api } from '../../api';
import { generationPath, type InstancePath } from '../api';
import { result } from '../requests';
import type { Preview, Revision, Source, Update } from './model';

export type Request =
  { kind: 'export' } | { kind: Exclude<Source, 'exchange'> } | { kind: 'exchange'; text: string };
const exchangePath = `${generationPath}/map-exchange-string` as const;

/** The first attempt never grants Lua consent. A 428 can be retried once by the user. */
export async function prepare(
  path: InstancePath,
  revision: Revision,
  request: Request,
  consent = false,
) {
  const params = { path };
  const grant = { allow_disabling_achievements: consent };
  switch (request.kind) {
    case 'export':
      return consent
        ? result(await api.POST(`${exchangePath}/export`, { params, body: grant }))
        : result(await api.GET(exchangePath, { params }));
    case 'exchange':
      return result(
        await api.POST(exchangePath, {
          params,
          body: { revision, map_exchange_string: request.text, ...grant },
        }),
      );
    case 'running-world':
      return result(
        await api.POST(`${generationPath}/running-world`, { params, body: { revision, ...grant } }),
      );
    case 'repair':
      return result(await api.POST(`${generationPath}/repair`, { params, body: { revision } }));
  }
}

export async function commit(path: InstancePath, change: Preview | Update) {
  const params = { path };
  if ('preview_id' in change) {
    const { preview_id, revision } = change;
    return result(
      await api.POST(`${generationPath}/apply`, { params, body: { preview_id, revision } }),
    );
  }
  return result(await api.POST(generationPath, { params, body: change }));
}
