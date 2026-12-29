<script lang="ts">
  import Icon, { type IconName } from './Icon.svelte';
  import ToggleRail from './ToggleRail.svelte';
  import { preventImplicitSubmit } from './gestures';

  let {
    name,
    label,
    icon,
    checkedLabel,
    checkedIcon,
    ariaLabel,
    invalid,
    errorId,
    hint,
    disabled,
    checked = $bindable(),
  }: {
    name?: string;
    label: string;
    icon?: IconName;
    checkedLabel?: string;
    checkedIcon?: IconName;
    ariaLabel?: string;
    invalid?: boolean;
    errorId?: string;
    hint?: string;
    disabled?: boolean;
    checked: boolean;
  } = $props();

  const id = $props.id();
  const symbol = $derived(checked && checkedIcon ? checkedIcon : icon);
</script>

<label class="latch">
  <input
    type="checkbox"
    {name}
    {disabled}
    value="true"
    aria-label={ariaLabel}
    bind:checked
    data-tooltip-id={hint ? id : undefined}
    aria-invalid={invalid}
    aria-describedby={errorId ?? (hint ? id : undefined)}
    onkeydown={(event) => {
      preventImplicitSubmit(event);
      if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
      if (checkedLabel && (event.key === 'ArrowLeft' || event.key === 'ArrowRight')) {
        event.preventDefault();
        checked = event.key === 'ArrowRight';
      }
    }}
  />
  {#if symbol}<Icon name={symbol} />{/if}
  {checked && checkedLabel ? checkedLabel : label}
  <ToggleRail choice={!!checkedLabel} />
</label>
{#if hint}
  <span class="tooltip" {id} role="tooltip" popover="hint">{hint}</span>
{/if}
