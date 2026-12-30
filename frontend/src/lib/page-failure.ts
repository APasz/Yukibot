import templates from '../generated/http-errors.json';
import { validateStatusDocument } from '../generated/status-validator';
import { STATUS_DOCUMENT_ID } from './pages';
import type { StatusDocument } from './status';

export function readStatusDocument(root: Document): StatusDocument {
  const element = root.getElementById(STATUS_DOCUMENT_ID);
  if (!element?.textContent) throw new Error('The error page content is missing.');
  const value: unknown = JSON.parse(element.textContent);
  if (!validateStatusDocument(value)) throw new Error('The error page content is invalid.');
  const retryUrl = value.page.retry_url;
  return retryUrl == null
    ? value
    : {
        ...value,
        page: { ...value.page, retry_url: window.yukibotBoot?.retryUrl(retryUrl) ?? retryUrl },
      };
}

export type PageFailure = { message: string; status?: number; retrying: boolean };

/** Render the same HTTP page when a request fails after the browser has loaded the shell. */
export function failurePage(failure: PageFailure, context: string): StatusDocument['page'] {
  const { message, status, retrying } = failure;
  const index =
    status === undefined ? undefined : templates.indices[status - templates.first_status];
  const template = templates.pages[index ?? templates.connection];
  if (!template) throw new Error('Missing HTTP error page.');
  const { illustration, ...content } = template;
  const document = {
    page: {
      ...content,
      badge_text: index === undefined ? 'Reconnecting' : String(status),
      icon_markup: templates.illustrations[illustration],
      context_label: context,
      detail_text: message,
      retry_url: retrying ? location.pathname + location.search + location.hash : null,
    },
  };
  if (!validateStatusDocument(document)) throw new Error('The HTTP error page is invalid.');
  return document.page;
}
