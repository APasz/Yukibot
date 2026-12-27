import Ajv from 'ajv/dist/2020';
import { describe, expect, it } from 'vitest';
import reportSchema from '../generated/report.schema.json';
import { validateRecording } from '../generated/recording-validator.js';
import artworkSchema from '../generated/ykart-v1.schema.json';
import type { Recording } from './types';

it('restricts YKArt credit URLs even when the validator skips URI format checks', () => {
  const validate = new Ajv({ validateFormats: false }).compile(artworkSchema);
  const canvas = { version: 1, width: 16, height: 16 };
  const layer = { source: 'layers/main.svg' };
  const url = 'https://example.org/@artist';
  expect(validate({ ...canvas, source_url: url, layers: [layer] })).toBe(true);
  for (const invalid of ['', 'logo.svg', 'file:///icon', 'https://user@example.org']) {
    expect(validate({ ...canvas, source_url: invalid, layers: [layer] })).toBe(false);
    const attribution = { licence_url: invalid };
    expect(validate({ ...canvas, layers: [{ ...layer, attribution }] })).toBe(false);
  }
});

describe('precompiled recording validator', () => {
  it('preserves runtime schema behavior for valid recordings and invalid drafts', () => {
    const reference = new Ajv({ strict: false, validateFormats: false }).compile(reportSchema);
    const recording: Recording = {
      schema_version: 1,
      id: '0e85df55-4482-464b-8320-4f59a7f93925',
      started_at_ms: 1000,
      duration_ms: 0,
      title: 'Example 🦊',
      notes: '',
      targets: [{ id: 'erin', label: 'Erin', url: 'https://example.invalid/ping', kind: 'node' }],
      probes: [],
      contexts: [],
      markers: [],
      monitored_app: null,
      bandwidth_tests: [],
    };
    expect(validateRecording(recording)).toBe(true);
    for (const value of [
      recording,
      { ...recording, schema_version: 2 },
      { ...recording, duration_ms: -1 },
      { ...recording, targets: [] },
      { ...recording, title: '🦊'.repeat(81) },
      { ...recording, extra: true },
      null,
    ]) {
      expect(validateRecording(value)).toBe(reference(value));
    }
  });
});
