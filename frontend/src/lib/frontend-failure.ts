import type { components } from '../generated/api';
import defaultDocument from '../generated/frontend-failure.json';
import { validateStatusDocument } from '../generated/status-validator';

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
