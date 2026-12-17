import Ajv from 'ajv/dist/2020';
import { describe, expect, it } from 'vitest';
import reportSchema from '../generated/report.schema.json';
import { validateRecording } from '../generated/recording-validator.js';
import type { Recording } from './types';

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
