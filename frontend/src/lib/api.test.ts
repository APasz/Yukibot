// @vitest-environment jsdom
import { describe, expect, it } from 'vitest';
import { ApiError, errorMessage, readSignal, validatedData } from './api';

describe('browser API responses', () => {
  const response = new Response(null, { status: 422 });
  const messages = { 422: 'Invalid settings' };

  it('provides usable feedback when an exception has a blank message', () => {
    expect(errorMessage(new Error('  '))).toBe('An unexpected error occurred.');
  });

  it('prefers a server explanation without overwriting shared messages', () => {
    const parse = (detail: unknown) => validatedData({ response, error: { detail } }, messages);
    expect(() => parse('Invalid amount')).toThrow('Invalid amount');
    expect(() => parse('  ')).toThrow('Invalid settings');
    expect(() => parse([null, {}])).toThrow('Invalid settings');
  });

  it('keeps validation paths and removes the framework prefix', () => {
    const path = ['body', 'rows', 1, 'amount'];
    const detail = [{ loc: path, msg: 'Value error, Invalid amount' }];
    expect(() => validatedData({ response, error: { detail } })).toThrow(
      expect.objectContaining({
        status: 422,
        issues: [{ path, message: 'Invalid amount' }],
      }),
    );
  });

  it('distinguishes expired sessions from empty successful responses', () => {
    expect(() => validatedData({ response: new Response(null, { status: 401 }) })).toThrow(
      ApiError,
    );
    expect(() => validatedData({ response: new Response() })).toThrow('empty response');
    expect(validatedData({ response: new Response(), data: false })).toBe(false);
  });

  it('ties reads to the view lifetime only when supplied', () => {
    const view = new AbortController();
    const bound = readSignal(view.signal);
    const independent = readSignal();
    view.abort();
    expect(bound.aborted).toBe(true);
    expect(independent.aborted).toBe(false);
  });
});
