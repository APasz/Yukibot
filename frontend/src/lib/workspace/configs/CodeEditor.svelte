<script lang="ts">
  import '@fontsource/fira-code/400.css';
  import { onMount, untrack } from 'svelte';
  import { Compartment, EditorState, type Extension } from '@codemirror/state';
  import {
    EditorView,
    highlightActiveLineGutter,
    keymap,
    lineNumbers,
    highlightSpecialChars,
  } from '@codemirror/view';
  import { bracketMatching, indentUnit, language, type Language } from '@codemirror/language';
  import {
    defaultKeymap,
    history,
    historyField,
    historyKeymap,
    indentWithTab,
  } from '@codemirror/commands';
  import { openSearchPanel, search, searchKeymap } from '@codemirror/search';
  import { MergeView } from '@codemirror/merge';
  import { changeGutter, diffConfig, restoreLine, type Edit } from './changes';
  import { flatBlack } from './flat-black';
  import type { Draft } from './draft.svelte';
  import type { EditorPreferences } from './preferences.svelte';
  import type { formatFor } from './languages';

  let {
    draft,
    locked,
    compare,
    narrow,
    preferences,
    format,
    parser = $bindable(),
    position = $bindable(),
    review,
  }: {
    draft: Draft;
    locked: boolean;
    compare: boolean;
    narrow: boolean;
    preferences: EditorPreferences;
    format: ReturnType<typeof formatFor>;
    parser: Language | null;
    position: string;
    review: () => void;
  } = $props();

  let container: HTMLDivElement;
  let editor = $state.raw<EditorView>();
  let saved = $state.raw<EditorView>();
  let showSaved = $state(false);
  let syntax = $state.raw<Extension>([]);
  let loadError = $state(false);
  const options = new Compartment();
  const mode = new Compartment();
  let scrollTop = 0;

  onMount(() => {
    let live = true;
    format?.load().then(
      (ext) => {
        if (live) syntax = ext;
      },
      () => {
        if (live) loadError = true;
      },
    );
    return () => {
      live = false;
    };
  });

  function settings(readonly: boolean, wrap: boolean, tabs: number) {
    return [
      EditorState.readOnly.of(readonly),
      EditorView.editable.of(!readonly),
      EditorState.tabSize.of(tabs),
      indentUnit.of(' '.repeat(tabs)),
      wrap ? EditorView.lineWrapping : [],
    ];
  }

  function cursor(state: EditorState) {
    const head = state.selection.main.head;
    const line = state.doc.lineAt(head);
    position = 'Ln ' + line.number + ', Col ' + (head - line.from + 1);
  }

  export function find() {
    const target = narrow && showSaved && saved ? saved : editor;
    if (target) openSearchPanel(target);
  }

  export function restore(row: Edit) {
    if (!editor || locked) return;
    editor.dispatch({ changes: restoreLine(editor.state.doc, row), userEvent: 'input.restore' });
  }

  $effect(() => {
    const original = draft.original;
    const split = compare;
    const { view, pair } = untrack(() => {
      const { wrap, tabs } = preferences.value;
      // Comparison uses a different view. Carry the selection and undo stack across the switch.
      const previous = editor?.state.doc === draft.text ? editor.state : undefined;
      const undo = previous?.field(historyField);
      function extensions(isSaved: boolean) {
        return [
          flatBlack,
          lineNumbers(),
          highlightActiveLineGutter(),
          highlightSpecialChars(),
          bracketMatching(),
          mode.of(syntax),
          options.of(settings(isSaved || locked, wrap, tabs)),
          EditorView.contentAttributes.of({
            'aria-label': (isSaved ? 'Saved ' : 'Draft ') + draft.file.path,
            spellcheck: 'false',
            tabindex: '0',
          }),
          search({ top: true }),
          keymap.of([...searchKeymap, ...defaultKeymap]),
        ];
      }
      const config = {
        doc: draft.text,
        selection: previous?.selection,
        extensions: [
          history(),
          undo ? historyField.init(() => undo) : [],
          keymap.of([
            {
              key: 'Mod-s',
              preventDefault: true,
              run: () => {
                if (!locked && draft.pending) review();
                return true;
              },
            },
            ...historyKeymap,
            indentWithTab,
          ]),
          split ? [] : changeGutter(original),
          extensions(false),
          EditorView.updateListener.of((update) => {
            if (update.docChanged) draft.text = update.state.doc;
            if (update.docChanged || update.selectionSet) cursor(update.state);
          }),
        ],
      };
      const pair = split
        ? new MergeView({
            parent: container,
            a: { doc: original, extensions: extensions(true) },
            b: config,
            diffConfig,
          })
        : undefined;
      const view = pair?.b ?? new EditorView({ parent: container, ...config });
      if (previous) (pair?.dom ?? view.scrollDOM).scrollTop = scrollTop;
      return { view, pair };
    });
    editor = view;
    saved = pair?.a;
    cursor(view.state);
    return () => {
      scrollTop = (pair?.dom ?? view.scrollDOM).scrollTop;
      if (pair) pair.destroy();
      else view.destroy();
    };
  });

  $effect(() => {
    const { tabs, wrap } = preferences.value;
    editor?.dispatch({ effects: options.reconfigure(settings(locked, wrap, tabs)) });
    saved?.dispatch({ effects: options.reconfigure(settings(true, wrap, tabs)) });
  });
  $effect(() => {
    editor?.dispatch({ effects: mode.reconfigure(syntax) });
    saved?.dispatch({ effects: mode.reconfigure(syntax) });
    parser = editor?.state.facet(language) ?? null;
  });
</script>

{#if loadError}<div class="notice" role="alert">
    Syntax highlighting unavailable. Editing as plain text.
  </div>{/if}
{#if compare}
  {@const original = draft.conflict ? 'Latest' : 'Saved'}
  <div class="labels">
    {#if narrow}
      <button aria-pressed={showSaved} onclick={() => (showSaved = true)}>{original}</button>
      <button aria-pressed={!showSaved} onclick={() => (showSaved = false)}>Draft</button>
    {:else}
      <span>{original}</span><span>Draft</span>
    {/if}
  </div>
{/if}
<div class="code" class:narrow class:original={showSaved} bind:this={container}></div>

<style>
  .code {
    min-height: 0;
    flex: 1;
    overflow: hidden;
    background: #000;
    font-synthesis: style;
  }
  .code :global(.cm-mergeView) {
    height: 100%;
    overflow: auto;
    overscroll-behavior: contain;
  }
  .code :global(.cm-merge-b),
  .labels span + span {
    border-left: 1px solid #222;
  }
  .labels {
    display: grid;
    grid-template-columns: 1fr 1fr;
    background: #111;
    color: #fff;
    font-weight: 650;
    font-size: 12px;
  }
  .labels span {
    padding: 7px 12px;
  }
  .labels button[aria-pressed='true'] {
    background: var(--mod-accent-surface);
    color: var(--mod-accent-text);
  }
  /* Both panes still measure at the same width, keeping matched lines aligned. */
  .narrow :global(.cm-mergeViewEditors) {
    display: grid;
    grid-template-columns: minmax(0, 1fr);
  }
  .narrow :global(.cm-mergeViewEditor) {
    grid-area: 1/1;
  }
  .narrow.original :global(.cm-mergeViewEditor:last-child),
  .narrow:not(.original) :global(.cm-mergeViewEditor:first-child) {
    visibility: hidden;
  }
</style>
