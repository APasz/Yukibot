<script lang="ts">
  import FieldError from '../../FieldError.svelte';
  import Icon from '../../Icon.svelte';
  import { readNumber, showNumber } from '../number-input';
  import type { Draft } from './draft.svelte';
  import { canReset, numberError, onNauvis, stepNumber, type Section } from './model';

  let { draft, section, planet }: { draft: Draft; section: Section; planet: string | null } =
    $props();
  const id = $props.id();
  const form = $derived(draft.form);
  const nauvis = $derived(!planet || planet === 'Nauvis');
  const groups = $derived(
    (draft.index.groups.get(section) ?? [])
      .map(({ name, numbers, toggles }) => {
        const visible = nauvis ? numbers : numbers.filter(([key, spec]) => !onNauvis(key, spec));
        const elevation = section === 'terrain' && nauvis;
        const count = visible.length + toggles.length + Number(elevation);
        return { name, numbers: visible, toggles, elevation, count };
      })
      .filter((group) => group.count > 0),
  );
  const largest = $derived(
    groups.length > 1 ? groups.reduce((a, b) => (a.count >= b.count ? a : b)) : undefined,
  );
</script>

{#if groups.length}
  <div class="options inset" style:--rows={groups.length - 1}>
    {#each groups as group (group.name)}
      <section class:tall={group === largest}>
        <h4>{group.name}</h4>
        {#if group.elevation}
          <label class:edited={draft.elevation !== undefined}>
            <span>Elevation</span>
            <select
              value={draft.elevation ?? form.elevation}
              onchange={(e) => draft.setElevation(e.currentTarget.value)}
            >
              {#each Object.entries(form.elevation_choices) as [value, label]}
                <option {value}>{label}</option>
              {/each}
            </select>
          </label>
        {/if}
        {#each group.toggles as [key, spec] (key)}
          <label class:edited={draft.toggles.has(key)}>
            <span>{spec.label}</span>
            <input
              type="checkbox"
              checked={draft.toggles.get(key) ?? spec.value}
              onchange={(e) => draft.setToggle(key, e.currentTarget.checked)}
            />
          </label>
        {/each}
        {#each group.numbers as [key, spec] (key)}
          {@const edited = draft.numbers.has(key)}
          {@const value = draft.number(key)}
          {@const error = edited ? numberError(spec, value) : undefined}
          {@const reset = canReset(spec)}
          {@const expression = edited ? null : spec.expression}
          <div class="setting" class:edited>
            <label
              ><span
                >{spec.label}{spec.kind === 'minutes' ? ' (min)' : ''}
                {#if expression != null}<small>Expression · {expression}</small
                  >{:else if spec.hint}<small>{spec.hint}</small>{/if}
              </span>
              <input
                type="number"
                {@attach showNumber(value, spec.reset === 'installed' ? spec.default : null)}
                min={spec.minimum}
                max={spec.maximum}
                step={spec.kind === 'integer' ? spec.step : 'any'}
                aria-label={spec.label}
                aria-invalid={!!error}
                aria-describedby={error ? id + '-' + key : undefined}
                data-tooltip={spec.hint ?? undefined}
                placeholder={error
                  ? ''
                  : expression != null
                    ? 'Custom'
                    : !edited && form.missing_world_settings.includes(key)
                      ? 'Missing'
                      : String(spec.default ?? 'Unset')}
                onkeydown={(e) => {
                  const next = stepNumber(e, value, spec);
                  if (next !== undefined) draft.setNumber(key, next);
                }}
                oninput={(e) => draft.setNumber(key, readNumber(e.currentTarget))}
              />
            </label>
            {#if error}<FieldError id={id + '-' + key} message={error} />{/if}
            <button
              aria-label={'Reset ' + spec.label}
              data-tooltip={reset
                ? 'Reset to ' + (spec.default ?? 'game default')
                : 'No installed default'}
              disabled={!reset}
              onclick={() => draft.setNumber(key, null)}><Icon name="undo" /></button
            >
          </div>
        {/each}
      </section>
    {/each}
  </div>
{/if}

<style>
  .options,
  section {
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    gap: 1px;
  }
  section {
    grid-template-rows: max-content;
  }
  h4,
  section > label {
    grid-column: 1 / -1;
  }
  h4 {
    margin: 0;
    color: var(--warm);
    font-size: 13px;
    padding: 9px 12px;
    background: #444345;
    box-shadow: inset 0 1px #ffffff18;
  }
  .setting,
  label {
    color: inherit;
    display: flex;
    align-items: center;
    gap: 6px;
    min-width: 0;
  }
  section > label,
  .setting {
    padding: 4px 9px 4px 12px;
    background: var(--mod-card-2);
    min-height: 46px;
  }
  label:hover:has(> input[type='checkbox']:enabled),
  label:has(> input[type='checkbox']:focus-visible) {
    background: var(--row-hover);
  }
  .setting {
    padding-right: 0;
    gap: 0;
  }
  label,
  span {
    flex: 1;
  }
  small {
    display: block;
    overflow-wrap: anywhere;
    color: var(--dim);
    margin-top: 2px;
    font-size: 11px;
  }
  .edited {
    box-shadow: inset 3px 0 var(--amber);
    color: var(--gold);
  }
  select,
  input[type='number'] {
    min-height: 32px;
    padding: 6px 7px;
    background: var(--steel);
    color: inherit;
    font: inherit;
    border: 1px solid var(--lip);
  }
  option {
    color: var(--light);
    background: var(--steel);
  }
  input[type='number'] {
    width: 105px;
    text-align: right;
  }
  input[aria-invalid='true'] {
    border-color: var(--mod-negative);
  }
  select {
    width: 55%;
  }
  button {
    width: 35px;
    padding: 0;
    border: none;
    background: transparent;
    color: var(--dim);
  }
  @container generation (width > 669px) {
    .options {
      grid-template-columns: repeat(2, minmax(0, 1fr));
    }
    .tall {
      grid-row: 1 / span var(--rows);
    }
    .tall:not(:first-child) {
      grid-column: 2;
    }
    section:only-child {
      grid-column: 1 / -1;
      grid-template-columns: subgrid;
    }
    section:only-child > .setting:last-child:nth-of-type(odd) {
      grid-column: 1 / -1;
    }
  }
  @media (pointer: coarse) {
    input[type='number'],
    select {
      min-height: 44px;
      font-size: 16px;
    }
  }
</style>
