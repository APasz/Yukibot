import { validatedData } from '../api';
import { redirectToSignIn } from '../signin';
import { validationMessages } from './api';

export function result<T>(response: { data?: T; error?: unknown; response: Response }): T {
  if (response.response.status === 401) redirectToSignIn();
  return validatedData(response, validationMessages);
}

function uploadBody(files: readonly File[]) {
  const form = new FormData();
  for (const file of files) form.append('upload', file);
  return form;
}

export function multipartUpload(files: readonly File[]) {
  return {
    body: { upload: files.map((file) => file.name) },
    bodySerializer: () => uploadBody(files),
  };
}

export function singleUpload(file: File) {
  return { body: { upload: file.name }, bodySerializer: () => uploadBody([file]) };
}

export function previewGone(response: Response) {
  return response.status === 404 || response.status === 410;
}
