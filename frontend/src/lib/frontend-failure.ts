import type { components } from '../generated/api';
import defaultDocument from '../generated/frontend-failure.json';
import { validateStatusDocument } from '../generated/status-validator';
import { validateFrontendPreview } from '../generated/frontend-preview-validator';

export function readFrontendFailurePreview():
  components['schemas']['FrontendFailurePreview'] | null {
  const element = window.document.getElementById('yukibot-frontend-preview');
  if (!element) return null;
  const value: unknown = JSON.parse(element.textContent ?? '');
  if (!validateFrontendPreview(value)) throw new Error('The frontend failure preview is invalid.');
  return value;
}

if (!validateStatusDocument(defaultDocument))
  throw new Error('The frontend recovery content is invalid.');
const document: components['schemas']['StatusPageDocument'] = defaultDocument;

export function frontendFailurePage(
  details: string,
): components['schemas']['StatusPageConfiguration'] {
  return {
    ...document.page,
    detail_text: details,
    retry_url: window.location.pathname + window.location.search + window.location.hash,
  };
}
