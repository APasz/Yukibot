/** Ignore small pointer movements when distinguishing a press from a drag. */
export const DRAG_THRESHOLD_PX = 5;

/** Keep Enter on a checkbox from activating the form's first submit button. */
export function preventImplicitSubmit(event: KeyboardEvent): void {
  if (event.key === 'Enter') event.preventDefault();
}
