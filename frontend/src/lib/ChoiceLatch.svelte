<script lang="ts" generics="Mode extends string">
  import type { Snippet } from 'svelte';
  import type { IconName } from './Icon.svelte';
  import { preventImplicitSubmit } from './gestures';
  import SelectionLabel from './SelectionLabel.svelte';
  import ToggleRail from './ToggleRail.svelte';

  type Pair<T> = readonly [T, T];
  type Triple<T> = readonly [T, T, T];
  type Choice =
    | {
        options: Pair<Mode>;
        checked: boolean;
        value?: never;
        keystones?: Pair<string>;
        markers?: Pair<IconName>;
      }
    | {
        options: Triple<Mode>;
        value: NoInfer<Mode>;
        checked?: never;
        keystones?: Triple<string>;
        markers?: Triple<IconName>;
      };

  let {
    label,
    compact = false,
    options,
    disabled,
    keystones,
    markers,
    summary,
    checked = $bindable(),
    value = $bindable(),
  }: Choice & {
    label: string;
    compact?: boolean;
    disabled?: boolean;
    summary?: Snippet<[Mode]>;
  } = $props();

  const id = $props.id();
  const selected = $derived.by(() => {
    if (options.length === 2) {
      if (typeof checked !== 'boolean') throw new Error(`Missing ${label} selection.`);
      return Number(checked);
    }
    const index = options.findIndex((option) => option === value);
    if (index < 0) throw new Error(`Unknown ${label} choice: ${value}`);
    return index;
  });
  let preview = $state<number>();
  const active = $derived(preview ?? selected);
  const next = $derived((selected + 1) % options.length);
</script>

<div
  class="latch"
  class:compact
  class:summary={!!summary}
  style:--rail-count={options.length}
  role="radiogroup"
  aria-label={compact || summary ? label : undefined}
  aria-labelledby={compact || summary ? undefined : id}
>
  {#if summary}
    {@render summary(options[active]!)}
  {:else if !compact}<span {id}>{label}</span>{/if}
  {#each options as option, index}
    <label class:active={index === active}>
      <!-- Only the next radio receives pointer presses. Arrow keys retain native radio navigation. -->
      <input
        type="radio"
        class:next={index === next}
        name={id}
        aria-label={summary ? option : undefined}
        value={options.length === 2 ? index === 1 : option}
        checked={index === selected}
        {disabled}
        onmousedown={(event) => event.preventDefault()}
        onchange={(event) => {
          if (options.length === 2) checked = index === 1;
          else value = option;
          event.currentTarget.focus({ preventScroll: true });
        }}
        onkeydown={preventImplicitSubmit}
      />
      {#if !summary}<SelectionLabel text={option} checkmark={false} />{/if}
    </label>
  {/each}
  <ToggleRail
    {selected}
    count={options.length}
    keystone={keystones?.[active]}
    marker={markers?.[active]}
    bind:preview
  />
</div>

<style>
  .latch {
    display: grid;
    isolation: isolate;
    grid-template-columns: repeat(var(--rail-count), minmax(0, 1fr));
    align-items: center;
    row-gap: 2px;
    min-height: 56px;
  }
  .compact {
    min-height: var(--control-height);
  }
  .summary {
    grid-template-columns: minmax(0, 1fr);
  }
  .summary label {
    display: contents;
  }
  span {
    grid-column: 1 / -1;
    padding-inline: 6px;
    font-weight: 600;
  }
  label {
    display: grid;
    padding-inline: 2px;
    color: var(--mod-muted);
    text-wrap: balance;
  }
  label.active {
    color: var(--mod-accent-text);
    font-weight: var(--selection-checked-weight);
  }
  input:not(.next) {
    pointer-events: none;
  }
</style>
