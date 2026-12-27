import '../../../resources/artwork/cats/live/art.js';
import '../../../resources/artwork/cats/live/cats.js';
import '../../../resources/artwork/cats/live/cats.css';

declare const YukibotCats: {
  mount(host: HTMLElement): { destroy(): void };
};

/** The controller owns the artwork, keyboard controls and motion preferences. */
export function perch(host: HTMLElement): () => void {
  return YukibotCats.mount(host).destroy;
}
