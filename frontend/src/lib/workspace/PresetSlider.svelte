<script lang="ts">
  import Slider from '../Slider.svelte';
  import type { PresetDirection } from '../slider';
  import { adjacentPreset, namedPreset, sliderIndex, type NumericPresets } from './settings';

  let {
    item,
    text,
    caption,
    invalid = false,
    disabled = false,
    update,
  }: {
    item: NumericPresets;
    text: string;
    caption?: string;
    invalid?: boolean;
    disabled?: boolean;
    update: (value: string) => void;
  } = $props();

  const scale = $derived({ min: 0, max: item.choices.length - 1, step: 1 });
  const stop = $derived(sliderIndex(item, text));
  const label = $derived(item.choices[stop]?.label ?? 'Custom');
  // One named stop enables captions for every stop, including ordinary values with units.
  const named = $derived(item.choices.some((choice) => namedPreset(choice, item.input_unit)));

  function chooseStop(index: number) {
    const choice = item.choices[index];
    if (!choice) throw new Error(`Invalid preset for ${item.label}.`);
    update(choice.raw_value);
  }

  function stepCustom(direction: PresetDirection) {
    const next = adjacentPreset(item, text, direction);
    if (next !== undefined) update(next);
  }
</script>

<Slider
  {scale}
  {disabled}
  label={item.label}
  caption={named && !caption ? (invalid ? '' : label) : caption}
  value={stop < 0 ? NaN : stop}
  valueText={stop < 0 ? 'Custom ' + text : label}
  {stepCustom}
  update={chooseStop}
/>
