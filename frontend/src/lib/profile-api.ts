import type { AliasProfile } from './aliases';
import { api, readSignal, validatedData } from './api';

/** Only a missing profile permits creation. Propagate validation and access errors. */
export async function fetchProfile(userId: string): Promise<AliasProfile | null> {
  const result = await api.GET('/api/aliases/users/{user_id}', {
    params: { path: { user_id: userId } },
    signal: readSignal(),
  });
  return result.response.status === 404 ? null : validatedData(result);
}

export function discordAvatar(userId: string | null, hash?: string | null): string | null {
  return userId && hash
    ? `https://cdn.discordapp.com/avatars/${userId}/${encodeURIComponent(hash)}.png?size=128`
    : null;
}
