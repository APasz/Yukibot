import { expect, it } from 'vitest';
import { tooltipText } from './tooltips';

it('omits final full stops and keeps the content of each hint', () => {
  expect(tooltipText('View the map.\nShift-click to open it.')).toBe(
    'View the map\nShift-click to open it',
  );
  expect(tooltipText('Check server.cfg. Then retry.')).toBe('Check server.cfg. Then retry');
  expect(tooltipText('127.0.0.1:26900')).toBe('127.0.0.1:26900');
  expect(tooltipText('Loading...')).toBe('Loading...');
});
