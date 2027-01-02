<script lang="ts">
  import Icon, { type IconName } from './Icon.svelte';
  import ToggleRail from './ToggleRail.svelte';
  import { preventImplicitSubmit } from './gestures';

  let {
    name,
    label,
    icon,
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
    ariaLabel?: string;
    invalid?: boolean;
    errorId?: string;
    hint?: string;
    disabled?: boolean;
    checked: boolean;
  } = $props();

  const id = $props.id();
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
    onkeydown={preventImplicitSubmit}
  />
  {#if icon}<Icon name={icon} />{/if}
  {label}
  <ToggleRail {checked} />
</label>
{#if hint}
  <span class="tooltip" {id} role="tooltip" popover="hint">{hint}</span>
{/if}
