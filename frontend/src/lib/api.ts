import createClient from 'openapi-fetch';
import type { paths } from '../generated/api';

export const api = createClient<paths>({
  baseUrl: window.location.origin,
  credentials: 'same-origin',
  cache: 'no-store',
});

/** Bound a read without treating an expired deadline as a cancelled view. */
export function readSignal(lifetime?: AbortSignal, timeoutMs = 30_000): AbortSignal {
  const deadline = AbortSignal.timeout(timeoutMs);
  return lifetime ? AbortSignal.any([lifetime, deadline]) : deadline;
}

export type ValidationIssue = {
  path: readonly (string | number)[];
  message: string;
  type?: string;
};

type ErrorMessage = string | ((response: Response) => string);
type ErrorMessages = Readonly<Partial<Record<number, ErrorMessage>>>;
const httpMessages: ErrorMessages = {
  401: 'Your session has expired. Sign in again to continue.',
  403: 'You do not have permission for this action.',
  413: 'The request is too large.',
  422: 'Check the submitted values.',
};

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
  messages?: ErrorMessages,
): T {
  const { ok, status } = result.response;
  if (!ok) {
    const message =
      messages?.[status] ??
      httpMessages[status] ??
      `The server returned HTTP ${status}. Please try again.`;
    throw new ApiError(status, typeof message === 'function' ? message(result.response) : message);
  }
  if (result.data === undefined) throw new Error('The server returned an empty response.');
  return result.data;
}

export function errorMessage(error: unknown): string {
  return error instanceof Error && error.message.trim()
    ? error.message
    : 'An unexpected error occurred.';
}

export function validatedData<T>(
  result: { data?: T; error?: unknown; response: Response },
  defaults?: ErrorMessages,
): T {
  if (result.response.ok) return requireData(result);
  const { status } = result.response;
  const error = result.error;
  if (error && typeof error === 'object' && 'detail' in error) {
    if (typeof error.detail === 'string' && error.detail.trim())
      throw new ApiError(status, error.detail);
    if (Array.isArray(error.detail)) {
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
        const type = 'type' in issue && typeof issue.type === 'string' ? issue.type : undefined;
        return [{ path, message: issue.msg.replace(/^Value error, /, ''), type }];
      });
      if (issues.length)
        throw new ApiError(status, issues.map(({ message }) => message).join(' '), issues);
    }
  }
  return requireData(result, defaults);
}
