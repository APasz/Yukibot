const arrows = [
  'ArrowUp',
  'ArrowUp',
  'ArrowDown',
  'ArrowDown',
  'ArrowLeft',
  'ArrowRight',
  'ArrowLeft',
  'ArrowRight',
] as const;
const letters = 'ba';
const maxGapMs = 3_000;

/** Track progress without keeping a buffer of the user's keystrokes. */
export function konamiCode() {
  let step = 0;
  let correct = true;
  let deadline = 0;

  function reset(): void {
    step = 0;
    correct = true;
  }

  function press(key: string, now: number): 'unlocked' | 'denied' | null {
    if (now > deadline) reset();
    deadline = now + maxGapMs;
    const letterIndex = step - arrows.length;
    if (key === 'Enter') {
      const result = letterIndex === letters.length ? (correct ? 'unlocked' : 'denied') : null;
      reset();
      return result;
    }
    if (key === arrows[step]) {
      step++;
    } else if (letterIndex >= 0 && letterIndex < letters.length && /^[a-z]$/i.test(key)) {
      correct &&= key.toLowerCase() === letters[letterIndex];
      step++;
    } else {
      // Another Up after Up, Up still leaves a valid starting pair.
      const previous = arrows[step - 1];
      reset();
      if (key === arrows[0]) step = previous === arrows[0] ? 2 : 1;
    }
    return null;
  }

  return { press, reset };
}
