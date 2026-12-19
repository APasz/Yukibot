import createClient from 'openapi-fetch';
import type { paths } from '../generated/api';

export const api = createClient<paths>({
  baseUrl: window.location.origin,
  credentials: 'same-origin',
  cache: 'no-store',
});

export type ValidationIssue = { path: readonly (string | number)[]; message: string };

export class ApiError extends Error {
  constructor(
    public readonly status: number,
    message: string,
    public readonly issues: readonly ValidationIssue[] = [],
  ) {
    super(message);
  }
}

export function sessionExpired(error: unknown): error is ApiError {
  return error instanceof ApiError && error.status === 401;
}

export function requireData<T>(
  result: { data?: T; response: Response },
  messages: Readonly<Partial<Record<number, string>>> = {},
): T {
  if (!result.response.ok || result.data === undefined) {
    const defaults: Record<number, string> = {
      401: 'Your session has expired. Sign in again to continue.',
      403: 'You do not have permission for this action.',
      413: 'This report is too large to save. Export it to keep a local copy.',
      422: 'The report did not pass validation. Export it to keep a local copy.',
    };
    throw new ApiError(
      result.response.status,
      messages[result.response.status] ??
        defaults[result.response.status] ??
        `The server returned HTTP ${result.response.status}. Please try again.`,
    );
  }
  return result.data;
}

export function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : 'An unexpected error occurred.';
}

export function validatedData<T>(
  result: { data?: T; error?: unknown; response: Response },
  defaults: Partial<Record<number, string>>,
): T {
  const messages: Partial<Record<number, string>> = { ...defaults };
  const error = result.error;
  if (error && typeof error === 'object' && 'detail' in error) {
    if (typeof error.detail === 'string') messages[result.response.status] = error.detail;
    else if (Array.isArray(error.detail)) {
      const details: unknown[] = error.detail;
      const issues = details.flatMap((issue): ValidationIssue[] => {
        if (
          !issue ||
          typeof issue !== 'object' ||
          !('msg' in issue) ||
          typeof issue.msg !== 'string'
        )
          return [];
        const path =
          'loc' in issue &&
          Array.isArray(issue.loc) &&
          issue.loc.every((part) => typeof part === 'string' || typeof part === 'number')
            ? issue.loc
            : [];
        return [{ path, message: issue.msg.replace(/^Value error, /, '') }];
      });
      if (issues.length && !result.response.ok)
        throw new ApiError(
          result.response.status,
          issues.map(({ message }) => message).join(' '),
          issues,
        );
    }
  }
  return requireData(result, messages);
}
