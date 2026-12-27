import { describe, expect, it } from 'vitest';
import historySchema from '../../generated/notification-history.schema.json';
import {
  commonInput,
  messagePreview,
  parseHistory,
  parseNotification,
  textLimits,
  truncateMessage,
} from './contracts';

describe('stored notification presentation compatibility', () => {
  it('rejects oversized snapshots before visiting their entries', () => {
    let inspected = false;
    const entry = {
      get notification(): never {
        inspected = true;
        throw new Error('Oversized history entries must not be inspected.');
      },
    };
    const entries = Array.from(
      { length: historySchema.properties.entries.maxItems + 1 },
      () => entry,
    );
    expect(() => parseHistory({ version: 1, owner_id: '123', entries })).toThrow(
      'Invalid notification history',
    );
    expect(inspected).toBe(false);
  });

  it('adds only new defaults and still rejects malformed history', () => {
    const notification = { ...commonInput({}), kind: 'message', tone: 'info', message: 'Stored' };
    const { variant: _variant, color: _color, ...legacyPresentation } = notification.presentation;
    const entry = {
      id: 'saved',
      notification: { ...notification, presentation: legacyPresentation },
      occurrences: 1,
      created_at_ms: 1000,
      updated_at_ms: 1000,
      backend_revision: 0,
      source: 'local',
      status: 'expired',
    };
    const history = { version: 1, owner_id: '123', entries: [entry] };
    const restored = parseHistory(history);
    expect(restored.entries[0]?.notification.presentation).toMatchObject({
      variant: null,
      color: null,
    });
    expect(parseHistory(restored)).toBe(restored);
    expect(
      parseHistory({
        ...history,
        entries: [
          {
            ...entry,
            notification: {
              ...commonInput({}),
              kind: 'operation',
              phase: 'running',
              progress: null,
              message: 'Working',
              presentation: legacyPresentation,
            },
          },
        ],
      }).entries[0]?.notification.kind,
    ).toBe('operation');
    expect(() =>
      parseHistory({
        ...history,
        entries: [
          {
            ...entry,
            notification: {
              ...notification,
              presentation: { ...legacyPresentation, color: 'purple' },
            },
          },
        ],
      }),
    ).toThrow('Invalid notification history');
    const { density: _density, ...incompletePresentation } = legacyPresentation;
    expect(() =>
      parseHistory({
        ...history,
        entries: [
          { ...entry, notification: { ...notification, presentation: incompletePresentation } },
        ],
      }),
    ).toThrow('Invalid notification history');
  });
});

describe('external notification text', () => {
  it('summarizes multiline and Unicode messages without breaking characters', () => {
    expect(messagePreview('  First\n\tsecond  ')).toBe('First second');
    expect(messagePreview('🦊'.repeat(181))).toBe(`${'🦊'.repeat(179)}…`);
    expect(messagePreview('🦊'.repeat(180))).toBe('🦊'.repeat(180));
    expect(messagePreview('🦊'.repeat(178) + ' end')).toBe('🦊'.repeat(178) + '…');
  });

  it('preserves text within the contract, including Unicode code points', () => {
    for (const message of [
      'Short feedback',
      'x'.repeat(textLimits.message),
      '🦊'.repeat(textLimits.message),
    ])
      expect(truncateMessage(message)).toBe(message);
  });

  it('marks truncated feedback without splitting Unicode characters or weakening validation', () => {
    const message = '🦊'.repeat(textLimits.message + 1);
    expect(truncateMessage(message, 'details')).toBe(message);
    expect(truncateMessage('🦊'.repeat(textLimits.details + 1), 'details')).toBe(
      '🦊'.repeat(textLimits.details - 1) + '…',
    );
    expect(() =>
      parseNotification({ ...commonInput({}), kind: 'message', tone: 'negative', message }),
    ).toThrow('Invalid notification');
    const bounded = truncateMessage(message);
    expect([...bounded]).toHaveLength(textLimits.message);
    expect(bounded).toBe('🦊'.repeat(textLimits.message - 1) + '…');
    expect(
      parseNotification({ ...commonInput({}), kind: 'message', tone: 'negative', message: bounded })
        .message,
    ).toBe(bounded);
  });
});
