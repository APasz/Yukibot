import type { components } from '../../generated/api';
import profile from '../../generated/artwork-svg.json';
import { api, readSignal } from '../api';
import { artworkLayer, artworkPath, type ArtworkSlot, type InstancePath } from './api';
import { result } from './requests';

export type InstalledArtwork = components['schemas']['ArtworkState'];
export type ChannelValues = components['schemas']['BannerImage']['values'];
type Layer = components['schemas']['Layer'];
type LayerImage = HTMLImageElement | SVGSVGElement;
export type BannerCanvas = {
  identity: string;
  focus: components['schemas']['Focus'];
  ratio: number;
  layers: { url: string; image: LayerImage; layer: Layer }[];
};

export async function readArtwork(path: InstancePath, slot: ArtworkSlot, signal: AbortSignal) {
  return result(
    await api.GET(`${artworkPath}/{slot}`, {
      params: { path: { ...path, slot } },
      signal: readSignal(signal),
    }),
  );
}

const opacityVariable = (channel: string) => `--yk-opacity-${channel}`;

export function channelOpacity(channel: string | null | undefined, authored: number) {
  return channel ? `var(${opacityVariable(channel)}, ${authored})` : authored;
}

/** One inherited value controls every matching layer and shape, each with its own fallback. */
export function updateChannels(
  style: CSSStyleDeclaration,
  before: ChannelValues,
  after: ChannelValues,
) {
  for (const channel of Object.keys(before)) {
    if (!Object.hasOwn(after, channel)) style.removeProperty(opacityVariable(channel));
  }
  for (const [channel, value] of Object.entries(after)) {
    if (before[channel] !== value) style.setProperty(opacityVariable(channel), String(value));
  }
}

const elements = new Set(profile.elements);
const attributes = new Set(profile.attributes);
const paint = new RegExp(`^(?:${profile.paintPattern})$`);
const channelName = new RegExp(profile.channelPattern);

/** Validate the parsed subtree before adopting it. Each shadow root owns its gradient IDs. */
function svgLayer(source: string): SVGSVGElement {
  if (source.includes('<!') || source.includes('<?'))
    throw new Error('Unexpected SVG declaration.');
  const xml = new DOMParser().parseFromString(source, 'image/svg+xml');
  const root = xml.documentElement;
  if (!(root instanceof SVGSVGElement)) throw new Error('Invalid SVG layer.');
  const walker = xml.createTreeWalker(root, NodeFilter.SHOW_ELEMENT);
  do {
    const node = walker.currentNode;
    if (!(node instanceof SVGElement) || (node !== root && !elements.has(node.localName)))
      throw new Error('Unsupported SVG element.');
    for (const { name, value, namespaceURI } of node.attributes) {
      if (namespaceURI === 'http://www.w3.org/2000/xmlns/') continue;
      if (node === root && name === 'viewBox') continue;
      if (!attributes.has(name)) throw new Error('Unsupported SVG attribute.');
      if (profile.paints.includes(name) && !paint.test(value))
        throw new Error('Unsupported SVG paint.');
    }
    const channel = node.getAttribute(profile.channel);
    if (channel !== null) {
      if (!channelName.test(channel)) throw new Error('Invalid SVG channel.');
      node.style.opacity = String(
        channelOpacity(channel, Number(node.getAttribute('opacity') ?? 1)),
      );
      node.style.transition = 'var(--channel-transition)';
    }
  } while (walker.nextNode());
  root.style.width = root.style.height = '100%';
  root.style.display = 'block';
  return root;
}

async function loadImage(url: string, inline: boolean, signal: AbortSignal): Promise<LayerImage> {
  if (inline) {
    const response = await fetch(url, { signal, mode: 'same-origin' });
    if (!response.ok) throw new Error(`SVG layer returned HTTP ${response.status}.`);
    return svgLayer(await response.text());
  }
  const image = new Image();
  image.alt = '';
  const cancel = () => image.removeAttribute('src');
  signal.addEventListener('abort', cancel, { once: true });
  try {
    image.src = url;
    await image.decode();
    return image;
  } finally {
    signal.removeEventListener('abort', cancel);
  }
}

export function mountLayer(element: HTMLElement, image: LayerImage) {
  const parent = image instanceof SVGSVGElement ? element.attachShadow({ mode: 'open' }) : element;
  parent.append(image);
}

export async function loadBanner(
  path: InstancePath,
  identity: string,
  signal: AbortSignal,
  previous?: BannerCanvas,
  installed?: InstalledArtwork,
): Promise<BannerCanvas> {
  const state = installed ?? (await readArtwork(path, 'banner', signal));
  signal.throwIfAborted();
  const { manifest, digests, inline_svg_sources } = state;
  if (state.slot !== 'banner' || state.problem || !manifest || state.identity !== identity)
    throw new Error('The installed banner changed while loading.');

  // Distinct layers may share identical bytes but need independent opacity and gradient IDs.
  const reusable = new Map(previous?.layers.map(({ url, image }) => [url, image]));
  const loading = new Map<string, Promise<LayerImage>>();
  const deadline = readSignal(signal);
  const layers = await Promise.all(
    manifest.layers.map(async (layer, index) => {
      const digest = digests[index];
      if (!digest) throw new Error('Missing artwork digest.');
      const url = artworkLayer(path, 'banner', digest);
      const duplicate = loading.get(url);
      if (duplicate) {
        const image = (await duplicate).cloneNode(true) as LayerImage;
        if (image instanceof HTMLImageElement) await image.decode();
        return { url, layer, image };
      }
      const cached = reusable.get(url);
      const pending = cached
        ? Promise.resolve(cached)
        : loadImage(url, inline_svg_sources.includes(layer.source), deadline);
      loading.set(url, pending);
      return { url, layer, image: await pending };
    }),
  );
  return { identity, focus: manifest.focus, ratio: manifest.width / manifest.height, layers };
}
