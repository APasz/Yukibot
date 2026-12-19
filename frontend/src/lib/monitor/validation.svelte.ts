import { tick } from 'svelte';
import { ApiError, errorMessage, type ValidationIssue } from '../api';

type Control = HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement;

/** Keep native and server validation in the same per-form feedback cycle. */
export function fieldErrors() {
  let messages = $state<Record<string, string>>({});

  function clear() {
    messages = {};
  }

  function set(name: string, message: string) {
    messages[name] = message;
  }

  async function focus(form: HTMLFormElement) {
    await tick();
    form.querySelector<Control>('[aria-invalid="true"]')?.focus();
  }

  function validate(form: HTMLFormElement) {
    clear();
    const invalid = form.querySelectorAll<Control>(':invalid[name]');
    if (!invalid.length) return true;
    for (const input of invalid) set(input.name, input.validationMessage);
    void focus(form);
    return false;
  }

  function report(
    form: HTMLFormElement,
    cause: unknown,
    fieldName: (issue: ValidationIssue) => string | number | undefined = (issue) =>
      issue.path.at(-1),
  ) {
    if (!(cause instanceof ApiError) || cause.status !== 422 || !cause.issues.length)
      return errorMessage(cause);
    const general: string[] = [];
    for (const issue of cause.issues) {
      const name = fieldName(issue);
      if (typeof name === 'string' && form.elements.namedItem(name)) set(name, issue.message);
      else general.push(issue.message);
    }
    void focus(form);
    return general.join(' ');
  }

  function clearField(name: string) {
    delete messages[name];
  }

  function field(name: string, related?: string) {
    return {
      name,
      error: messages[name],
      oninput: () => {
        clearField(name);
        if (related) clearField(related);
      },
    };
  }

  return { clear, clearField, set, focus, validate, field, report };
}
