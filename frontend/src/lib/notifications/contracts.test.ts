import { describe, expect, it } from 'vitest';
import { commonInput, parseNotification, textLimits, truncateMessage } from './contracts';

describe('external notification text', () => {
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
