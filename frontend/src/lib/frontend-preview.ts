import type { components } from '../generated/api';
import { validateFrontendPreview } from '../generated/frontend-preview-validator';

export function readFrontendFailurePreview():
  components['schemas']['FrontendFailurePreview'] | null {
  const element = window.document.getElementById('yukibot-frontend-preview');
  if (!element) return null;
  const value: unknown = JSON.parse(element.textContent ?? '');
  if (!validateFrontendPreview(value)) throw new Error('The frontend failure preview is invalid.');
  return value;
}
