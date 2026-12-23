const modifiedDate = new Intl.DateTimeFormat(undefined, {
  dateStyle: 'medium',
  timeStyle: 'short',
});

export function formatModified(modified: string | number) {
  return modifiedDate.format(typeof modified === 'string' ? Date.parse(modified) : modified);
}

export function quantity(count: number, unit: string) {
  return count + ' ' + unit + (count === 1 ? '' : 's');
}
