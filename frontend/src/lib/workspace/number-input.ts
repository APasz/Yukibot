/** Leave partially typed numbers and explicit spellings of an implicit default intact. */
export function showNumber(value: number | null, implicit?: number | null) {
  return (input: HTMLInputElement) => {
    const current = readNumber(input);
    if (Object.is(current, value)) return;
    // Scaling can invalidate a number the browser can still display. Keep the text editable.
    if (
      input.matches(':focus') &&
      (Number.isNaN(value) || (current ?? implicit) === (value ?? implicit))
    )
      return;
    input.value = value !== null && Number.isFinite(value) ? String(value) : '';
  };
}

/** Invalid, partially typed input must never become a request to reset the field. */
export function readNumber(input: HTMLInputElement, divisor = 1): number | null {
  if (input.value === '' && !input.validity.badInput) return null;
  return checkedNumber(input.value, input.valueAsNumber / divisor);
}

/** Reject a non-zero mantissa that underflowed to zero during parsing or scaling. */
export function checkedNumber(text: string, value = Number(text)): number {
  return value === 0 && /^[^eE]*[1-9]/.test(text) ? NaN : value;
}
