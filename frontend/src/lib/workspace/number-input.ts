/** Leave partially typed numbers and explicit spellings of an implicit default intact. */
export function showNumber(value: number | null, implicit?: number | null) {
  return (input: HTMLInputElement) => {
    const current = readNumber(input);
    if (Object.is(current, value)) return;
    if (input.matches(':focus') && (current ?? implicit) === (value ?? implicit)) return;
    input.value = value !== null && Number.isFinite(value) ? String(value) : '';
  };
}

/** Invalid, partially typed input must never become a request to reset the field. */
export function readNumber(input: HTMLInputElement, divisor = 1): number | null {
  return input.value === '' && !input.validity.badInput ? null : input.valueAsNumber / divisor;
}
