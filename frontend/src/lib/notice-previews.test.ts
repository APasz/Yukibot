import { describe, expect, it, vi } from 'vitest';
import {
  findNoticeScenario,
  noticeScenarios,
  previewPageLabels,
  previewResponse,
} from './notice-previews';

describe('inline notice previews', () => {
  it('covers each standalone page with distinct, shareable scenarios', () => {
    expect(new Set(noticeScenarios.map((scenario) => scenario.id)).size).toBe(
      noticeScenarios.length,
    );
    expect(new Set(noticeScenarios.map((scenario) => scenario.page))).toEqual(
      new Set(Object.keys(previewPageLabels)),
    );
    for (const scenario of noticeScenarios) expect(findNoticeScenario(scenario.id)).toBe(scenario);
    expect(() => findNoticeScenario('missing')).toThrow('Unknown inline notice preview');
  });

  it('keeps edits to one preview separate from later previews', () => {
    const scenario = structuredClone(findNoticeScenario('aliases-validation'));
    if (scenario.page !== 'aliases') throw new Error('Expected an aliases preview.');
    scenario.state.draft.values.display_name = 'Changed';
    const original = findNoticeScenario(scenario.id);
    if (original.page !== 'aliases') throw new Error('Expected an aliases preview.');
    expect(original.state.draft.values.display_name).toBe('Preview user');
  });

  it('never forwards mutations or unknown requests to a live fetch', async () => {
    const liveFetch = vi.fn(() => {
      throw new Error('Live requests are forbidden.');
    });
    vi.stubGlobal('fetch', liveFetch);
    try {
      for (const [method, path] of [
        ['PUT', '/api/aliases/users/123'],
        ['POST', '/api/app-installer/nodes/yuki/start'],
        ['GET', '/api/unhandled'],
        ['GET', 'https://example.invalid/external'],
      ] as const) {
        const response = previewResponse(
          new Request(new URL(path, 'https://preview.invalid'), { method }),
        );
        expect(response.status).toBe(409);
        expect(await response.json()).toHaveProperty('detail');
      }
      expect(liveFetch).not.toHaveBeenCalled();
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
