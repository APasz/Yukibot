/** CodeMirror adaptation of APasz's Flat Black 1.0.2. See Flat-Black-LICENSE.txt. */
import { HighlightStyle, syntaxHighlighting, syntaxTree } from '@codemirror/language';
import {
  Decoration,
  EditorView,
  ViewPlugin,
  type DecorationSet,
  type ViewUpdate,
} from '@codemirror/view';
import { Prec, RangeSetBuilder } from '@codemirror/state';
import { tags as t } from '@lezer/highlight';

const accent = {
  comment: '#7799a8',
  constant: '#f1742b',
  key: '#c792ea',
  quoted: '#cca879',
  entity: '#ffcb6b',
  punctuation: '#c2c2c2',
  call: '#6e9cfd',
  tag: '#f07178',
  added: '#00e8a2',
  delimiter: '#89ddff',
  invalid: '#ff5370',
  keyword: '#f53cc7',
  variable: '#eeffff',
  plain: '#c3e88d',
};

function diffPalette(color: string) {
  return { color, line: color + '14', text: color + '33' };
}
export const removed = diffPalette(accent.tag);
export const added = diffPalette(accent.added);

export const syntax = HighlightStyle.define([
  { tag: t.comment, color: accent.comment, fontStyle: 'italic' },
  { tag: [t.punctuation, t.operator], color: accent.punctuation },
  { tag: t.variableName, color: accent.variable },
  { tag: [t.typeName, t.className, t.heading], color: accent.entity },
  { tag: [t.propertyName, t.attributeName], color: accent.key },
  { tag: [t.function(t.variableName), t.function(t.propertyName), t.bracket], color: accent.call },
  { tag: [t.number, t.bool, t.null, t.atom, t.constant(t.variableName)], color: accent.constant },
  { tag: [t.keyword, t.logicOperator], color: accent.keyword },
  { tag: t.string, color: accent.quoted },
  { tag: t.tagName, color: accent.tag },
  { tag: [t.angleBracket, t.escape, t.regexp], color: accent.delimiter },
  { tag: t.invalid, color: accent.invalid },
]);

const editor = EditorView.theme(
  {
    '&': {
      backgroundColor: '#000',
      color: '#fff',
      height: '100%',
      fontSize: 'var(--code-size, 13.5px)',
    },
    '&.cm-focused': { outline: 'none' },
    '.cm-scroller': {
      fontFamily: 'var(--code-font)',
      lineHeight: '1.55',
      overflow: 'auto',
      scrollbarColor: '#222 transparent',
      overscrollBehavior: 'contain',
    },
    '.cm-content': { padding: '10px 0', caretColor: '#fff' },
    '.cm-line': { padding: '0 10px' },
    '.cm-gutters': { backgroundColor: '#000', color: '#888', border: 'none' },
    '.cm-lineNumbers .cm-gutterElement': {
      minWidth: '3em',
      padding: '0 7px 0 5px',
      fontSize: '.88em',
      lineHeight: '1.76',
    },
    '.cm-activeLineGutter': { backgroundColor: '#000', color: '#fff' },
    '.cm-content ::selection,.cm-content::selection': { backgroundColor: '#222', color: '#fff' },
    '.cm-searchMatch': { backgroundColor: '#1b2d38', outline: 'none' },
    '.cm-searchMatch.cm-searchMatch-selected': { backgroundColor: '#2b4656' },
    '.cm-panels': { backgroundColor: '#000', color: '#fff', borderColor: '#222' },
    '.cm-panel.cm-search': { fontSize: '13px', padding: '6px 32px 6px 10px' },
    '.cm-search input[type=checkbox]': {
      display: 'inline',
      width: 'auto',
      minHeight: 0,
      verticalAlign: 'middle',
    },
    '.cm-search .cm-textfield': {
      background: '#000',
      borderColor: '#222',
      color: '#fff',
      width: 'min(180px,95%)',
      display: 'inline',
      minHeight: '32px',
    },
    '.cm-search button': {
      background: '#111',
      border: '1px solid #222',
      color: '#fff',
      minHeight: '32px',
      padding: '3px 8px',
      textTransform: 'none',
    },
    '.cm-search button:hover': { background: '#222' },
    '.cm-matchingBracket': { backgroundColor: '#1b2d38', color: 'inherit' },
    '.cm-changeGutter': { width: '3px' },
    '.cm-modified': { backgroundColor: accent.comment },
    '&.cm-merge-a .cm-changedLine': { background: removed.line },
    '&.cm-merge-b .cm-changedLine': { background: added.line },
    '&.cm-merge-a .cm-changedText': { background: removed.text },
    '&.cm-merge-b .cm-changedText': { background: added.text },
    '&.cm-merge-a .cm-changedLineGutter': { background: removed.color },
    '&.cm-merge-b .cm-changedLineGutter': { background: added.color },
  },
  { dark: true },
);

export const flatBlack = [editor, syntaxHighlighting(syntax)];

const keys = [
  accent.key,
  accent.entity,
  '#f78c6c',
  accent.invalid,
  '#c17e70',
  '#82aaff',
  accent.tag,
  accent.key,
  accent.plain,
];
const brackets = [
  accent.call,
  accent.key,
  accent.tag,
  accent.constant,
  accent.entity,
  accent.added,
];
function marks(colors: string[]) {
  return colors.map((color) => Decoration.mark({ attributes: { style: 'color:' + color } }));
}
const keyMarks = marks(keys);
const pairMarks = marks(brackets);

/** Only decorate parsed JSON inside the viewport. Arrays affect brackets but not object keys. */
function nesting(view: EditorView) {
  const builder = new RangeSetBuilder<Decoration>();
  for (const { from, to } of view.visibleRanges) {
    let depth = 0,
      objects = 0;
    syntaxTree(view.state).iterate({
      from,
      to,
      enter(node) {
        if (node.name === 'Object') objects++;
        if (node.name === 'Object' || node.name === 'Array') depth++;
        if (node.from < from || node.from >= to || node.to === node.from) return;
        const palette =
          node.name === 'PropertyName'
            ? keyMarks
            : '{}[]'.includes(node.name)
              ? pairMarks
              : undefined;
        if (palette)
          builder.add(
            node.from,
            node.to,
            palette[Math.max(0, (palette === keyMarks ? objects : depth) - 1) % palette.length]!,
          );
      },
      leave(node) {
        if (node.name === 'Object') objects--;
        if (node.name === 'Object' || node.name === 'Array') depth--;
      },
    });
  }
  return builder.finish();
}

// Put the depth-specific mark inside CodeMirror's generic property/brace highlight.
export const jsonDepth = Prec.highest(
  ViewPlugin.fromClass(
    class {
      decorations: DecorationSet;
      constructor(view: EditorView) {
        this.decorations = nesting(view);
      }
      update(change: ViewUpdate) {
        if (
          change.viewportChanged ||
          change.docChanged ||
          syntaxTree(change.state) !== syntaxTree(change.startState)
        )
          this.decorations = nesting(change.view);
      }
    },
    { decorations: (plugin) => plugin.decorations },
  ),
);
