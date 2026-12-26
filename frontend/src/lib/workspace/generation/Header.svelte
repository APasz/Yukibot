<script lang="ts">
  import Icon from '../../Icon.svelte';
  import { readNumber, showNumber } from '../number-input';
  import type { Draft } from './draft.svelte';
  import type { State } from './model';
  let {
    draft,
    state,
    disabled,
    onexchange,
    onsync,
  }: { draft: Draft; state: State; disabled: boolean; onexchange: () => void; onsync: () => void } =
    $props();
  const seed = $derived(draft.form.numbers.seed!);
  function roll() {
    draft.setNumber(
      'seed',
      seed.minimum + Math.floor(Math.random() * (seed.maximum - seed.minimum + 1)),
    );
  }
</script>

<header>
  <div class="title">
    <h3>World generation</h3>
    <small>Next world only</small>
  </div>
  <div class="grille"></div>
  <div class="seed">
    <label
      >Seed
      <input
        type="number"
        {disabled}
        min={seed.minimum}
        max={seed.maximum}
        step={seed.step}
        placeholder="Random"
        aria-label="Map seed"
        title={seed.hint ?? undefined}
        {@attach showNumber(draft.number('seed'))}
        oninput={(e) => draft.setNumber('seed', readNumber(e.currentTarget))}
      />
    </label>
    <button
      class="bevel"
      {disabled}
      aria-label="Roll a new seed"
      title="Roll a new seed"
      onclick={roll}><Icon name="shuffle" /></button
    >
  </div>
  <div class="tools">
    <button class="bevel" {disabled} onclick={onexchange}><Icon name="repeat" />Map exchange</button
    >
    <button
      class="bevel"
      disabled={disabled || !state.running_world_mapgen_available}
      title={state.running_world_mapgen_available
        ? 'Preview the running world settings'
        : 'A running world snapshot is required'}
      aria-label="Sync running world"
      onclick={onsync}><Icon name="refresh" />Sync<span>running world</span></button
    >
  </div>
</header>

<style>
  header,
  .tools,
  .seed,
  label {
    display: flex;
    align-items: center;
  }
  header {
    background: linear-gradient(180deg, #ffffff0d, transparent 42%), var(--steel);
    box-shadow:
      inset 0 2px #ffffff15,
      0 2px #0005;
    gap: 14px;
    min-height: 64px;
    padding: 10px 14px;
    border-bottom: 1px solid var(--cut);
  }
  h3 {
    margin: 0;
    font-size: 17px;
    font-weight: 780;
    line-height: 1.25;
    letter-spacing: -0.35px;
    color: var(--warm);
    text-shadow: 0 1px 1px #000;
  }
  small {
    color: var(--dim);
    font-size: 11px;
  }
  .grille {
    flex: 1;
    background: repeating-linear-gradient(90deg, #0004 0 2px, #ffffff0b 2px 4px);
    box-shadow: inset 0 1px 2px #0004;
    height: 25px;
  }
  .tools,
  .seed {
    gap: 3px;
  }
  span {
    margin-left: -4px;
  }
  label {
    gap: 10px;
    color: var(--warm);
    font-weight: 650;
    font-size: 13px;
  }
  input {
    border: 1px solid var(--lip);
    box-shadow: inset 1px 2px 3px #0008;
    color: var(--light);
    background: #252426;
    width: 110px;
    font-size: 13px;
    letter-spacing: 0.035em;
    text-align: center;
    min-height: 36px;
    padding: 0 5px;
  }
  input:invalid {
    border-color: var(--mod-negative);
  }
  button {
    min-height: 36px;
  }
  .seed button {
    padding: 0;
    width: 37px;
  }
  @container generation (max-width:900px) {
    span {
      display: none;
    }
  }
  @container generation (max-width:669px) {
    header {
      display: grid;
      grid-template-columns: 1fr auto;
      padding: 9px;
      gap: 9px;
    }
    .grille {
      display: none;
    }
    .tools {
      grid-column: 1/-1;
    }
    .tools button {
      flex: 1;
      padding-inline: 5px;
    }
    span {
      display: inline;
    }
    h3 {
      font-size: 15px;
    }
    label {
      gap: 4px;
    }
    input {
      width: 95px;
      letter-spacing: 0;
    }
  }
  @container generation (max-width:420px) {
    header {
      padding: 7px;
      gap: 6px;
    }
    span {
      display: none;
    }
    h3 {
      font-size: 14px;
    }
    label {
      font-size: 11px;
    }
    .seed button {
      width: 30px;
    }
    input {
      width: 88px;
      font-size: 12px;
    }
  }
  @media (pointer: coarse) {
    button,
    input {
      min-height: 44px;
    }
    input:focus {
      width: 116px;
      font-size: 16px;
    }
  }
</style>
