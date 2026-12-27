<script lang="ts">
  import FieldError from '../../FieldError.svelte';
  import '@fontsource/fira-code/400.css';
  import type { Draft } from './draft.svelte';
  import { lineCount, type Span } from './names';
  import Mosaic from './Mosaic.svelte';

  let { draft, locked }: { draft: Draft; locked: boolean } = $props();
  const errorId = $props.id();
  const splitWidth = 680;
  const lineHeight = 24;
  let width = $state(0);
  let field: HTMLTextAreaElement;
  let prefix: HTMLSpanElement;
  let scroll = $state(0);
  let left = 0;
  let height = $state(0);
  let selection = $state.raw<{ index: number; span: Span }>();
  const located = $derived(
    selection && draft.spans[selection.index] === selection.span ? selection.index : undefined,
  );
  const lines = $derived(lineCount(draft.text));
  const first = $derived(Math.floor(scroll / lineHeight));
  const visible = $derived(
    Math.max(0, Math.min(lines - first, Math.ceil(height / lineHeight) + 1)),
  );

  function restore(node: HTMLTextAreaElement) {
    const current = draft;
    if (current.cursor) {
      const { start, end, top, left } = current.cursor;
      node.setSelectionRange(start, end);
      node.scrollTop = top;
      node.scrollLeft = left;
    }
    return {
      destroy() {
        current.cursor = {
          start: node.selectionStart,
          end: node.selectionEnd,
          // Detached textareas report zero scroll offsets.
          top: scroll,
          left,
        };
      },
    };
  }

  function locate(index: number) {
    const matches = draft.index.positions.get(draft.names[index]!)!;
    const next = located === undefined ? 0 : (matches.indexOf(located) + 1) % matches.length;
    const target = matches[next]!;
    const span = draft.spans[target]!;
    selection = { index: target, span };
    const { start, end, line } = span;
    field.focus({ preventScroll: true });
    field.setSelectionRange(start, end);
    field.scrollTop = (line - 3) * lineHeight;
    // Native selection does not pan to an offscreen match on a long comma-separated line.
    if (field.scrollWidth > field.clientWidth) {
      const lineStart = field.value.lastIndexOf('\n', start - 1) + 1;
      prefix.textContent = field.value.slice(lineStart, start);
      field.scrollLeft = prefix.scrollWidth - field.clientWidth / 4;
      prefix.textContent = '';
    }
  }
</script>

<div class="raw validated-fields" bind:clientWidth={width}>
  <div class="source">
    <div class="code" style:--line-height={lineHeight + 'px'}>
      <span class="prefix" aria-hidden="true" bind:this={prefix}></span>
      <div class="gutter" aria-hidden="true">
        <div style:transform={'translateY(-' + (scroll % lineHeight) + 'px)'}>
          {#each Array(visible) as _, i}
            {@const line = first + i + 1}
            <span class:marked={located !== undefined && draft.spans[located]?.line === line}
              >{line}</span
            >
          {/each}
        </div>
      </div>
      <textarea
        aria-label="Raw names"
        aria-invalid={!!draft.issues.error}
        aria-describedby={draft.issues.error ? errorId : undefined}
        readonly={locked}
        spellcheck="false"
        autocorrect="off"
        wrap="off"
        bind:this={field}
        bind:clientHeight={height}
        value={draft.text}
        use:restore
        onscroll={(event) => {
          scroll = event.currentTarget.scrollTop;
          left = event.currentTarget.scrollLeft;
        }}
        oninput={() => draft.edit(field.value)}
      ></textarea>
      {#if draft.issues.error}<FieldError id={errorId} message={draft.issues.error} />{/if}
    </div>
    <div class="help">
      {#if draft.group.supports_commas}Quote names containing commas.{:else}Separate names by comma
        or newline.{/if}
    </div>
  </div>
  {#if width >= splitWidth}
    <Mosaic {draft} {locked} {locate} {located} />
  {/if}
</div>

<style>
  .raw,
  .source {
    display: flex;
    min-width: 0;
  }
  .source {
    flex: 0 0 max(280px, 39%);
    flex-direction: column;
    min-height: var(--name-height);
  }
  .source:only-child {
    flex-basis: 100%;
  }
  .code {
    flex: 1;
    display: flex;
    position: relative;
    background: var(--mod-bg);
  }
  .code,
  .code textarea {
    font-family: 'Fira Code', ui-monospace, monospace;
    font-size: 0.82rem;
    line-height: var(--line-height);
    letter-spacing: 0;
  }
  .code textarea,
  .gutter {
    position: absolute;
    inset: 0 auto 0 0;
    padding-block: 10px;
  }
  .prefix {
    position: absolute;
    visibility: hidden;
    overflow: hidden;
    width: 0;
    white-space: pre;
  }
  .gutter {
    width: 3.2rem;
    overflow: hidden;
    color: var(--mod-muted);
    background: var(--mod-card-2);
    border-right: var(--rule);
    text-align: right;
  }
  .gutter span {
    display: block;
    padding-right: 10px;
  }
  .marked {
    background: var(--mod-accent-surface);
    box-shadow: inset 2px 0 var(--mod-accent);
    color: var(--mod-accent-text);
  }
  .code textarea {
    left: 3.2rem;
    width: calc(100% - 3.2rem);
    height: 100%;
    border: 0;
    resize: none;
    white-space: pre;
  }
  .help {
    padding: 9px 12px;
    min-height: var(--control-height);
    border-top: var(--rule);
    font-size: 0.75rem;
    color: var(--mod-muted);
  }
  @media (pointer: coarse) {
    .code,
    .code textarea {
      font-size: 1rem;
    }
  }
</style>
