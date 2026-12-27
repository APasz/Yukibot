<script lang="ts">
  import type { Language } from '@codemirror/language';
  import { presentableDiff } from '@codemirror/merge';
  import { highlightCode } from '@lezer/highlight';
  import Icon from '../../Icon.svelte';
  import { changes, diffConfig, type Edit } from './changes';
  import { added, removed, syntax } from './flat-black';
  import type { Text } from '@codemirror/state';
  import { parseText } from './draft.svelte';

  let {
    original,
    text,
    conflict = false,
    creating = false,
    locked = false,
    language = null,
    restore,
  }: {
    original: Text | string;
    text: Text | string;
    conflict?: boolean;
    creating?: boolean;
    locked?: boolean;
    language?: Language | null;
    restore?: (row: Edit) => void;
  } = $props();
  const rows = $derived(
    changes(
      typeof original === 'string' ? parseText(original) : original,
      typeof text === 'string' ? parseText(text) : text,
    ),
  );
  const target = $derived(restore ? 'Draft' : 'Proposed');
  const perPage = 80;
  const maxHighlightedLength = 10_000;
  let requested = $state(0);
  const last = $derived(Math.max(0, Math.ceil(rows.length / perPage) - 1));
  const page = $derived(Math.min(requested, last));
  const start = $derived(page * perPage);
  let review: HTMLDivElement;

  function goTo(index: number) {
    requested = index;
    review.scrollTop = 0;
  }

  function fragments(text: string, ranges: readonly { from: number; to: number }[]) {
    const pieces: { text: string; classes: string; changed: boolean }[] = [];
    let offset = 0,
      index = 0;
    function append(token: string, classes: string) {
      const end = offset + token.length;
      while (offset < end) {
        while (index < ranges.length && ranges[index]!.to <= offset) index++;
        const range = ranges[index];
        const changed = !!range && range.from <= offset;
        const to = range ? Math.min(end, changed ? range.to : range.from) : end;
        pieces.push({ text: text.slice(offset, to), classes, changed });
        offset = to;
      }
    }
    if (language && text.length < maxHighlightedLength)
      highlightCode(text, language.parser.parse(text), syntax, append, () => {});
    else append(text, '');
    return pieces;
  }
</script>

{#snippet value(
  text: string | undefined,
  ranges: { from: number; to: number }[],
  inserted: boolean,
)}
  {@const palette = inserted ? added : removed}
  <code
    class:added={inserted}
    style:--line-color={palette.line}
    style:--change={palette.text}
    style:--sign={palette.color}
    >{#if text === undefined}<span class="muted">—</span>{:else if !text}<span class="muted"
        >Empty line</span
      >{:else}{#each fragments(text, ranges) as piece}<span
          class={piece.classes}
          class:changed={piece.changed}>{piece.text}</span
        >{/each}{/if}</code
  >
{/snippet}

<div class="review" class:readonly={!restore} bind:this={review}>
  {#if !rows.length}
    {#if creating}
      <p>This will create an empty file.</p>
    {:else if typeof original === 'string' && typeof text === 'string' && original !== text}
      <p>Only line endings changed.</p>
    {:else}
      <p>No text differences.</p>
    {/if}
  {:else}
    <div class="grid heading">
      <span>Line</span><span data-target={target}>{conflict ? 'Latest' : 'Saved'}</span><span
        >{target}</span
      >
      {#if restore}<span></span>{/if}
    </div>
    {#each rows.page(start, perPage) as row}
      {@const deleted = row.after === undefined}
      {@const number = deleted ? row.savedLine : row.line}
      {@const diff = presentableDiff(row.before ?? '', row.after ?? '', diffConfig)}
      <div class="grid">
        <span class="number">{number}</span>
        {@render value(
          row.before,
          diff.map((c) => ({ from: c.fromA, to: c.toA })),
          false,
        )}
        {@render value(
          row.after,
          diff.map((c) => ({ from: c.fromB, to: c.toB })),
          true,
        )}
        {#if restore}
          <button
            disabled={locked}
            aria-label={(deleted ? 'Restore deleted line ' : 'Restore line ') + number}
            data-tooltip="Restore line"
            onclick={() => restore?.(row)}><Icon name="undo" /></button
          >
        {/if}
      </div>
    {/each}
  {/if}
</div>
{#if last}
  <div class="action-group">
    <button disabled={!page} onclick={() => goTo(page - 1)}>Previous</button>
    <span>{page + 1} / {last + 1}</span>
    <button disabled={page === last} onclick={() => goTo(page + 1)}>Next</button>
  </div>
{/if}

<style>
  .review {
    background: #000;
    color: #fff;
    flex: 1;
    min-height: 0;
    overflow: auto;
  }
  .readonly {
    --code-size: 12px;
    --code-font: ui-monospace, monospace;
    --tab-size: 4;
    --restore-column: 0px;
    max-height: 42dvh;
  }
  .grid {
    display: grid;
    grid-template-columns: 54px minmax(0, 1fr) minmax(0, 1fr) var(
        --restore-column,
        var(--control-height)
      );
    gap: 1px;
    background: #222;
    border-bottom: 1px solid #222;
  }
  .grid > * {
    padding: 10px;
    background: #000;
    min-width: 0;
  }
  .heading {
    position: sticky;
    top: 0;
    color: #aaa;
    font-size: 12px;
    font-weight: 650;
  }
  .heading span {
    padding-block: 7px;
    background: #111;
  }
  .number {
    font-variant-numeric: tabular-nums;
    color: #999;
    font-size: 12px;
  }
  .grid code {
    font: 400 var(--code-size)/1.55 var(--code-font);
    white-space: pre-wrap;
    overflow-wrap: anywhere;
    background: linear-gradient(var(--line-color), var(--line-color)), #000;
    tab-size: var(--tab-size);
  }
  .changed {
    background: var(--change);
  }
  button {
    border: 0;
  }
  p {
    padding: 12px;
  }
  .action-group {
    align-items: center;
  }
  @container (max-width:650px) {
    .grid {
      grid-template-columns: 40px minmax(0, 1fr) var(--restore-column, var(--control-height));
    }
    .grid > * {
      padding: 6px;
    }
    .number,
    .grid button {
      grid-row: 1/3;
    }
    .grid button {
      grid-column: 3;
    }
    code {
      grid-column: 2;
    }
    code::before {
      content: '− ';
      color: var(--sign);
    }
    code.added::before {
      content: '+ ';
    }
    .heading span:nth-child(3) {
      display: none;
    }
    .heading span:nth-child(2)::after {
      content: ' → ' attr(data-target);
    }
  }
</style>
