import templates from '../generated/http-errors.json';
import { validateStatusDocument } from '../generated/status-validator';
import type { StatusDocument } from './status';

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
