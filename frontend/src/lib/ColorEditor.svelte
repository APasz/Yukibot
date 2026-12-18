<script lang="ts">
  import { onMount, untrack } from 'svelte';
  import ColorCode from './ColorCode.svelte';
  import Icon from './Icon.svelte';
  import {
    COLOR_CHANNEL_SPACES,
    COLOR_FORMATS,
    CONTRAST_REQUIREMENTS,
    colorChannels,
    colorContrast,
    colorFromChannels,
    formatColor,
    requireColor,
    type ColorChannels,
    type ColorFormat,
    type Rgba,
  } from './color';

  interface EyeDropper {
    open: (options: { signal: AbortSignal }) => Promise<{ sRGBHex: string }>;
  }
  type EyeDropperConstructor = new () => EyeDropper;

  let {
    label,
    value,
    original,
    background,
    allowAlpha = false,
    resetRevision = 0,
    isDefault,
    onchange,
    onreset,
    onrestore,
    onclose,
  }: {
    label: string;
    value: string;
    original: string;
    background: string;
    allowAlpha?: boolean;
    resetRevision?: number;
    isDefault: boolean;
    onchange: (value: string) => void;
    onreset: () => void;
    onrestore: () => void;
    onclose: () => void;
  } = $props();

  const ids = $props.id();
  let current = $state.raw<Rgba>(untrack(() => requireColor(value, allowAlpha)));
  let hsv = $state.raw<ColorChannels>(untrack(() => colorChannels(current, 'hsv')));
  let format = $state<ColorFormat>('hex');
  let gamutMapped = $state(false);
  let contrastBackground = $state(untrack(() => background));
  let lastEmitted = untrack(() => value);
  let lastResetRevision = untrack(() => resetRevision);
  let backgroundRevision = $state(0);
  let dragBounds: DOMRect | null = null;
  let dragFrame = 0;
  let pointerX = 0;
  let pointerY = 0;
  let eyeDropper = $state.raw<EyeDropperConstructor | undefined>(undefined);
  let sampling = $state(false);
  let samplingError = $state<string | null>(null);
  let samplingController: AbortController | null = null;
  let scrollClientWidth = $state(0);
  let scrollOffsetWidth = $state(0);

  const scrollbarWidth = $derived(Math.max(0, scrollOffsetWidth - scrollClientWidth));
  const canonical = $derived(formatColor(current));
  const channels = $derived(format === 'hex' ? null : colorChannels(current, format, hsv[0]));
  const channelDefinitions = $derived(
    format === 'hex' ? null : COLOR_CHANNEL_SPACES[format].channels,
  );
  const contrast = $derived(
    colorContrast(requireColor(canonical, allowAlpha), requireColor(contrastBackground)),
  );
  const hueColor = $derived(`hsl(${hsv[0]} 100% 50%)`);

  $effect(() => {
    if (value !== lastEmitted || resetRevision !== lastResetRevision) {
      current = requireColor(value, allowAlpha);
      hsv = colorChannels(
        current,
        'hsv',
        untrack(() => hsv[0]),
      );
      lastEmitted = value;
      lastResetRevision = resetRevision;
      gamutMapped = false;
    }
  });

  onMount(() => {
    eyeDropper = (window as Window & { EyeDropper?: EyeDropperConstructor }).EyeDropper;
    return () => {
      cancelAnimationFrame(dragFrame);
      samplingController?.abort();
    };
  });

  async function sampleScreen(): Promise<void> {
    if (!eyeDropper || sampling) return;
    samplingController = new AbortController();
    sampling = true;
    samplingError = null;
    try {
      const result = await new eyeDropper().open({ signal: samplingController.signal });
      setColor({ ...requireColor(result.sRGBHex), alpha: current.alpha });
    } catch (cause) {
      if (!(cause instanceof DOMException && cause.name === 'AbortError'))
        samplingError = 'Could not sample the screen. Try again or enter a colour code.';
    } finally {
      sampling = false;
      samplingController = null;
    }
  }

  function setColor(color: Rgba, mapped = false, nextHsv?: ColorChannels): void {
    current = color;
    hsv = nextHsv ?? colorChannels(color, 'hsv', hsv[0]);
    gamutMapped = mapped;
    lastEmitted = formatColor(color);
    onchange(lastEmitted);
  }

  function setHsv(next: ColorChannels): void {
    const result = colorFromChannels('hsv', next, current.alpha);
    if (!result.ok) throw new TypeError(result.error);
    setColor(result.color, result.gamutMapped, next);
  }

  function updatePlane(): void {
    dragFrame = 0;
    if (!dragBounds) return;
    const saturation = Math.max(
      0,
      Math.min(100, ((pointerX - dragBounds.left) / dragBounds.width) * 100),
    );
    const brightness = Math.max(
      0,
      Math.min(100, (1 - (pointerY - dragBounds.top) / dragBounds.height) * 100),
    );
    setHsv([hsv[0], saturation, brightness]);
  }

  function movePlane(event: PointerEvent): void {
    if (!dragBounds || !(event.currentTarget as HTMLElement).hasPointerCapture(event.pointerId))
      return;
    pointerX = event.clientX;
    pointerY = event.clientY;
    if (!dragFrame) dragFrame = requestAnimationFrame(updatePlane);
  }

  function stopPlane(event: PointerEvent): void {
    const target = event.currentTarget as HTMLElement;
    if (!target.hasPointerCapture(event.pointerId)) return;
    pointerX = event.clientX;
    pointerY = event.clientY;
    cancelAnimationFrame(dragFrame);
    if (event.type === 'pointerup') updatePlane();
    dragFrame = 0;
    dragBounds = null;
    target.releasePointerCapture(event.pointerId);
  }

  function keyPlane(event: KeyboardEvent): void {
    const step = event.shiftKey ? 10 : 1;
    const next: ColorChannels = [...hsv];
    switch (event.key) {
      case 'ArrowLeft':
        next[1] = Math.max(0, next[1] - step);
        break;
      case 'ArrowRight':
        next[1] = Math.min(100, next[1] + step);
        break;
      case 'ArrowUp':
        next[2] = Math.min(100, next[2] + step);
        break;
      case 'ArrowDown':
        next[2] = Math.max(0, next[2] - step);
        break;
      default:
        return;
    }
    event.preventDefault();
    setHsv(next);
  }

  function editChannel(event: Event, index: number): void {
    const input = event.currentTarget as HTMLInputElement;
    if (format === 'hex' || !channels || !input.reportValidity()) return;
    const next: ColorChannels = [...channels];
    next[index] = input.valueAsNumber;
    const result = colorFromChannels(format, next, current.alpha);
    input.setCustomValidity(result.ok ? '' : result.error);
    if (!result.ok) input.reportValidity();
    else {
      const hueIndex = COLOR_CHANNEL_SPACES[format].channels.findIndex(
        (channel) => channel.unit === '°',
      );
      const hue = next[hueIndex] ?? hsv[0];
      setColor(result.color, result.gamutMapped, colorChannels(result.color, 'hsv', hue));
    }
  }

  function clearChannelValidity(
    input: HTMLInputElement,
    _channels: ColorChannels,
  ): { update: () => void } {
    return { update: () => input.setCustomValidity('') };
  }
</script>

<div class="editor" style:--editor-scrollbar-width={`${scrollbarWidth}px`}>
  <div
    class="editor-scroll"
    bind:clientWidth={scrollClientWidth}
    bind:offsetWidth={scrollOffsetWidth}
  >
    <header>
      <h3>{label}</h3>
      <div class="header-actions action-group">
        {#if eyeDropper}<button
            type="button"
            class="icon-button"
            aria-label="Pick a colour from the screen"
            title="Pick a colour from the screen"
            disabled={sampling}
            onclick={() => void sampleScreen()}><Icon name="pipette" /></button
          >{/if}
        <button class="icon-button" type="button" aria-label="Close colour picker" onclick={onclose}
          ><Icon name="close" /></button
        >
      </div>
    </header>
    <div class="editor-body">
      {#if samplingError}<p class="gamut-notice" role="alert">{samplingError}</p>{/if}

      <button
        type="button"
        class="color-plane"
        style:--hue-color={hueColor}
        aria-label={`Saturation ${hsv[1].toFixed(0)}%, brightness ${hsv[2].toFixed(0)}%`}
        aria-describedby={`${ids}-plane-help`}
        onpointerdown={(event) => {
          if (!event.isPrimary || event.button !== 0) return;
          event.preventDefault();
          event.currentTarget.focus();
          dragBounds = event.currentTarget.getBoundingClientRect();
          event.currentTarget.setPointerCapture(event.pointerId);
          pointerX = event.clientX;
          pointerY = event.clientY;
          updatePlane();
        }}
        onpointermove={movePlane}
        onpointerup={stopPlane}
        onpointercancel={stopPlane}
        onlostpointercapture={() => {
          dragBounds = null;
          cancelAnimationFrame(dragFrame);
          dragFrame = 0;
        }}
        onkeydown={keyPlane}
      >
        <span class="plane-handle" style:left={`${hsv[1]}%`} style:top={`${100 - hsv[2]}%`}></span>
      </button>
      <span class="sr-only" id={`${ids}-plane-help`}
        >Use left and right arrows for saturation, up and down for brightness. Hold Shift for larger
        steps.</span
      >

      <div class="slider-row">
        <label for={`${ids}-hue`}>Hue</label>
        <input
          class="hue-slider"
          id={`${ids}-hue`}
          type="range"
          min="0"
          max="360"
          step="0.1"
          value={hsv[0]}
          oninput={(event) => setHsv([event.currentTarget.valueAsNumber, hsv[1], hsv[2]])}
        />
        <output for={`${ids}-hue`}>{hsv[0].toFixed(0)}°</output>
      </div>

      {#if allowAlpha}
        <div class="slider-row">
          <label for={`${ids}-alpha`}>Opacity</label>
          <input
            id={`${ids}-alpha`}
            type="range"
            min="0"
            max="1"
            step="0.01"
            value={current.alpha}
            oninput={(event) => setColor({ ...current, alpha: event.currentTarget.valueAsNumber })}
          />
          <output for={`${ids}-alpha`}>{Math.round(current.alpha * 100)}%</output>
        </div>
      {/if}

      <div class="comparison">
        <button
          type="button"
          class="original"
          aria-label="Restore original colour"
          title="Restore original colour"
          onclick={onrestore}
        >
          <span class="preview-color" style:--preview-color={original}></span><span
            >Original <Icon name="undo" /></span
          >
        </button>
        <div class="selected">
          <span class="preview-color" style:--preview-color={canonical}></span><span>Selected</span>
        </div>
      </div>
      <div class="code-row">
        <ColorCode
          label={`${format.toUpperCase()} colour code`}
          value={canonical}
          {format}
          {allowAlpha}
          copyable
          embedded
          {resetRevision}
          onchange={setColor}
        >
          {#snippet prefix()}
            <label class="sr-only" for={`${ids}-format`}>Colour format</label>
            <select class="color-format" id={`${ids}-format`} bind:value={format}>
              {#each COLOR_FORMATS as option}<option value={option}>{option.toUpperCase()}</option
                >{/each}
            </select>
          {/snippet}
        </ColorCode>
      </div>

      {#if channels && channelDefinitions && format !== 'hex'}
        {#key resetRevision}
          <div class="channels">
            {#each channelDefinitions as channel, index}
              <label>
                <span>{channel.label}{channel.unit ? ` ${channel.unit}` : ''}</span>
                <input
                  use:clearChannelValidity={channels}
                  type="number"
                  aria-label={`${format.toUpperCase()} ${channel.label}`}
                  min={channel.min}
                  max={channel.max}
                  step={channel.step}
                  value={Number(
                    channels[index]!.toFixed(Math.max(0, Math.ceil(-Math.log10(channel.step)))),
                  )}
                  required
                  onchange={(event) => editChannel(event, index)}
                  oninput={(event) => event.currentTarget.setCustomValidity('')}
                  onkeydown={(event) => {
                    if (event.key === 'Enter') {
                      event.preventDefault();
                      event.currentTarget.blur();
                    }
                  }}
                />
              </label>
            {/each}
          </div>
        {/key}
      {/if}
      {#if gamutMapped}<p class="gamut-notice" role="status">
          Outside sRGB; adjusted for this setting.
        </p>{/if}

      <details>
        <summary
          >Contrast & accessibility
          <span class="contrast-score"
            ><span class="sr-only">WCAG contrast ratio </span>{(
              Math.floor(contrast * 100) / 100
            ).toFixed(2)}:1</span
          >
        </summary>
        <div class="contrast-content">
          <label class="contrast-label" for={`${ids}-background`}>Comparison background</label>
          <div class="background-controls">
            <ColorCode
              id={`${ids}-background`}
              label="Comparison background"
              value={contrastBackground}
              embedded
              resetRevision={backgroundRevision}
              onchange={(color) => {
                contrastBackground = formatColor(color);
              }}
            />
            <div class="background-shortcuts action-group">
              {#each [{ label: 'Panel', color: background }, { label: 'White', color: '#FFFFFF' }, { label: 'Black', color: '#000000' }] as option}
                <button
                  type="button"
                  aria-pressed={contrastBackground === option.color}
                  onclick={() => {
                    backgroundRevision += 1;
                    contrastBackground = option.color;
                  }}>{option.label}</button
                >
              {/each}
            </div>
          </div>
          <div
            class="contrast-preview"
            style:color={canonical}
            style:background={contrastBackground}
          >
            <span>Aa</span><span>The quick brown fox</span>
          </div>
          <ul class="contrast-checks">
            {#each CONTRAST_REQUIREMENTS as requirement}
              <li data-passes={contrast >= requirement.minimum}>
                <span>{requirement.label}</span><span
                  ><Icon name={contrast >= requirement.minimum ? 'check' : 'close'} />{contrast >=
                  requirement.minimum
                    ? 'Pass'
                    : 'Fail'} · {requirement.minimum}:1</span
                >
              </li>
            {/each}
          </ul>
        </div>
      </details>
    </div>

    <footer class="action-group">
      <button type="button" disabled={isDefault} onclick={onreset}
        ><Icon name="refresh" />Use default</button
      >
      <button type="button" class="primary" onclick={onclose}>Done</button>
    </footer>
  </div>
</div>

<style>
  .editor {
    --focus-outline-offset: -3px;
    --editor-border-width: 1px;
    --editor-scrollbar-size: 8px;
    --editor-scrollbar-rail: max(var(--editor-scrollbar-size), var(--editor-scrollbar-width));
    display: grid;
    grid-template-rows: minmax(0, 1fr);
    flex: 1 1 auto;
    width: calc(100% - var(--editor-scrollbar-rail));
    min-width: 0;
    min-height: 0;
    border: var(--editor-border-width) solid var(--mod-border-hot);
    background: var(--mod-card);
    box-shadow: 0 16px 48px rgb(0 0 0 / 45%);
  }
  header,
  footer {
    position: sticky;
    z-index: 1;
    display: flex;
    align-items: stretch;
    justify-content: space-between;
    gap: 0;
    background: var(--mod-card-2);
  }
  .editor-scroll {
    min-height: 0;
    /* Extend the native scrollbar along the whole frame, outside its border. */
    margin-block: calc(-1 * var(--editor-border-width));
    margin-inline-end: calc(-1 * var(--editor-scrollbar-rail) - var(--editor-border-width));
    padding-block: var(--editor-border-width);
    padding-inline-end: calc(
      var(--editor-scrollbar-rail) - var(--editor-scrollbar-width) + var(--editor-border-width)
    );
    overflow: auto;
    overscroll-behavior: contain;
    scrollbar-gutter: stable;
    scroll-padding-block: calc(var(--control-height) + 12px);
  }
  @supports selector(::-webkit-scrollbar) {
    .editor-scroll {
      scrollbar-width: auto;
      scrollbar-color: auto;
    }
    .editor-scroll::-webkit-scrollbar {
      width: var(--editor-scrollbar-size);
      height: var(--editor-scrollbar-size);
    }
    .editor-scroll::-webkit-scrollbar-thumb {
      border-radius: 0;
      background: var(--mod-scrollbar-thumb);
    }
    .editor-scroll::-webkit-scrollbar-thumb:hover {
      background: var(--mod-muted);
    }
    .editor-scroll::-webkit-scrollbar-button {
      display: none;
    }
  }
  header {
    top: 0;
    border-bottom: 1px solid var(--mod-border);
  }
  h3 {
    flex: 1;
    margin: 0;
    align-self: center;
    padding: 10px 12px;
    font-size: 0.95rem;
  }
  .icon-button {
    width: var(--control-height);
    min-height: var(--control-height);
    padding: 0;
    background: transparent;
  }
  .header-actions {
    border-width: 0 0 0 1px;
  }
  .color-plane {
    position: relative;
    display: block;
    width: 100%;
    height: 190px;
    min-height: 130px;
    padding: 0;
    border: 0;
    overflow: hidden;
    touch-action: none;
    cursor: crosshair;
  }
  .color-plane,
  .color-plane:hover:enabled {
    background:
      linear-gradient(to top, #000, transparent), linear-gradient(to right, #fff, transparent),
      var(--hue-color);
  }
  .plane-handle {
    position: absolute;
    width: 14px;
    height: 14px;
    border: 2px solid white;
    border-radius: 50%;
    box-shadow: 0 0 0 1px #000;
    transform: translate(-50%, -50%);
    pointer-events: none;
  }
  .slider-row {
    display: grid;
    grid-template-columns: auto minmax(0, 1fr) 44px;
    align-items: center;
    gap: 8px;
    padding: 0 12px;
    border-bottom: 1px solid var(--mod-border);
    font-size: 0.75rem;
  }
  output {
    color: var(--mod-muted);
    font-variant-numeric: tabular-nums;
    text-align: right;
  }
  input[type='range'] {
    width: 100%;
    min-height: var(--control-height);
    height: var(--control-height);
    padding: 0;
    margin: 0;
    border: 0;
    cursor: pointer;
  }
  .hue-slider {
    --hue-gradient: linear-gradient(to right, #f00, #ff0, #0f0, #0ff, #00f, #f0f, #f00);
    appearance: none;
    background: transparent;
  }
  .hue-slider::-webkit-slider-runnable-track {
    height: 12px;
    background: var(--hue-gradient);
  }
  .hue-slider::-moz-range-track {
    height: 12px;
    background: var(--hue-gradient);
  }
  .hue-slider::-webkit-slider-thumb {
    appearance: none;
    width: 18px;
    height: 18px;
    margin-top: -3px;
    background: transparent;
    border: 2px solid #fff;
    border-radius: 50%;
    box-shadow: 0 0 0 1px #000;
  }
  .hue-slider::-moz-range-thumb {
    width: 14px;
    height: 14px;
    background: transparent;
    border: 2px solid #fff;
    border-radius: 50%;
    box-shadow: 0 0 0 1px #000;
  }
  .comparison {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 1px;
    background: var(--mod-border);
    border-bottom: 1px solid var(--mod-border);
  }
  .original,
  .selected {
    display: grid;
    grid-template-rows: 24px auto;
    justify-content: stretch;
    gap: 0;
    padding: 0;
    border: 0;
    background: var(--mod-card);
    font-size: 0.7rem;
    font-weight: 400;
  }
  .original > span:last-child,
  .selected > span:last-child {
    display: flex;
    align-items: center;
    gap: 5px;
    padding: 6px 12px;
    color: var(--mod-muted);
  }
  .original:hover:enabled {
    background: var(--mod-card-2);
  }
  .original :global(.icon) {
    width: 12px;
    height: 12px;
  }
  .preview-color {
    display: block;
    height: 100%;
    width: 100%;
    background:
      linear-gradient(var(--preview-color), var(--preview-color)),
      repeating-conic-gradient(#888 0% 25%, #ddd 0% 50%) 0 / 12px 12px;
  }
  .code-row {
    border-bottom: 1px solid var(--mod-border);
  }
  .contrast-label {
    padding: 8px 12px;
    font-size: 0.75rem;
  }
  .color-format {
    flex: 0 0 80px;
    width: 80px;
    min-height: var(--control-height);
    padding: 4px 8px;
    border: 0;
    border-inline-end: 1px solid var(--mod-border);
    background: var(--mod-card);
    font-size: 0.75rem;
  }
  .channels {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 1px;
    border-bottom: 1px solid var(--mod-border);
    background: var(--mod-border);
  }
  .channels label {
    display: grid;
    gap: 4px;
    min-width: 0;
    padding: 6px 8px;
    font-size: 0.7rem;
    color: var(--mod-muted);
    background: var(--mod-card);
  }
  .channels input {
    padding: 6px 0;
    border: 0;
    background: transparent;
    font-size: 0.75rem;
  }
  .gamut-notice {
    margin: 0;
    padding: 8px 12px;
    font-size: 0.7rem;
    line-height: 1.5;
    color: var(--mod-warning-text);
    border-bottom: 1px solid var(--mod-border);
  }
  details {
    margin: 0;
    padding: 0;
    border: 0;
  }
  summary {
    min-height: var(--control-height);
    padding: 10px 12px;
    font-size: 0.75rem;
    cursor: pointer;
  }
  .contrast-content {
    display: grid;
    border-top: 1px solid var(--mod-border);
  }
  .background-controls {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    align-items: stretch;
  }
  .background-shortcuts {
    border: 0;
    border-inline-start: 1px solid var(--mod-border);
  }
  .background-shortcuts button {
    min-height: var(--control-height);
    padding: 4px 8px;
    font-size: 0.7rem;
  }
  .background-shortcuts [aria-pressed='true'] {
    background: var(--mod-accent-wash);
    color: var(--mod-accent-text);
    box-shadow: inset 0 2px var(--mod-accent);
  }
  .contrast-preview {
    display: flex;
    align-items: center;
    gap: 12px;
    padding: 8px 12px;
    border-block: 1px solid var(--mod-border);
  }
  .contrast-preview > span:first-child {
    font-size: 1.5rem;
  }
  .contrast-preview > span:last-child {
    font-size: 0.8rem;
  }
  .contrast-score {
    float: inline-end;
    margin-inline-start: 8px;
    font-size: 0.8rem;
    font-weight: 700;
    font-variant-numeric: tabular-nums;
  }
  .contrast-checks {
    display: grid;
    gap: 4px;
    list-style: none;
    padding: 8px 12px 0;
    margin: 0;
    font-size: 0.7rem;
  }
  .contrast-checks li,
  .contrast-checks li > span:last-child {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 6px;
  }
  .contrast-checks :global(.icon) {
    width: 12px;
    height: 12px;
  }
  .contrast-checks [data-passes='false'] > span:last-child {
    color: var(--mod-warning-text);
  }
  footer button {
    flex: 1;
    font-size: 0.75rem;
  }
  footer {
    bottom: 0;
    border: 0;
    border-top: 1px solid var(--mod-border);
  }
  @media (max-width: 520px) {
    .color-plane {
      height: 170px;
    }
  }
</style>
