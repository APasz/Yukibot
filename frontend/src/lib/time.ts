/** Honour the account's hour cycle without changing the viewer's locale. */
export function clockFields(use24Hour: boolean) {
  return {
    hourCycle: use24Hour ? 'h23' : 'h12',
    hour: use24Hour ? '2-digit' : 'numeric',
    minute: '2-digit',
  } as const;
}
