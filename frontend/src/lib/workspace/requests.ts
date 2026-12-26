import { validatedData } from '../api';
import { redirectToSignIn } from '../signin';
import { validationMessages } from './api';

export function result<T>(response: { data?: T; error?: unknown; response: Response }): T {
  if (response.response.status === 401) redirectToSignIn();
  return validatedData(response, validationMessages);
}

/** Only the tab holding the original files can interrupt an upload by navigating away. */
async function sendUpload(request: Request) {
  const warn = (event: BeforeUnloadEvent) => event.preventDefault();
  window.addEventListener('beforeunload', warn);
  try {
    return await fetch(request);
  } finally {
    window.removeEventListener('beforeunload', warn);
  }
}

function uploadOptions(files: readonly File[]) {
  const first = files[0];
  if (!first) throw new Error('Select at least one file to upload.');
  const label = files.length === 1 ? first.name : `${files.length} files`;
  return {
    headers: { 'X-Upload-Label': encodeURIComponent(label) },
    fetch: sendUpload,
    bodySerializer() {
      const form = new FormData();
      for (const file of files) form.append('upload', file);
      return form;
    },
  };
}

export function multipartUpload(files: readonly File[]) {
  return {
    body: { upload: files.map((file) => file.name) },
    ...uploadOptions(files),
  };
}

export function singleUpload(file: File) {
  return { body: { upload: file.name }, ...uploadOptions([file]) };
}

export function previewGone(response: Response) {
  return response.status === 404 || response.status === 410;
}
