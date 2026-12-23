import { StreamLanguage, type StreamParser } from '@codemirror/language';
import { properties } from '@codemirror/legacy-modes/mode/properties';
import { toml } from '@codemirror/legacy-modes/mode/toml';
import { shell } from '@codemirror/legacy-modes/mode/shell';
import { dockerFile } from '@codemirror/legacy-modes/mode/dockerfile';
import type { Extension } from '@codemirror/state';
import { jsonDepth } from './flat-black';
import { extension } from './catalogue';

function stream(
  parser: StreamParser<unknown>,
  translate: (style: string | null, value: string) => string | null,
) {
  return StreamLanguage.define({
    ...parser,
    token(input, state) {
      const style = parser.token(input, state);
      return translate(style, input.current());
    },
  });
}

const ini = stream(properties, (style, value) => {
  if (style === 'def') return 'atom';
  if (style === 'quote') return 'content';
  return style ?? (value === '=' ? 'separator' : null);
});
const tables = stream(toml, (style, value) =>
  style === 'atom' && value.startsWith('[') ? 'propertyName' : style,
);

interface Format {
  name: string;
  load: () => Promise<Extension>;
}
const propertiesFormat = { name: 'Properties', load: async () => ini };
const yaml = { name: 'YAML', load: async () => (await import('@codemirror/lang-yaml')).yaml() };
const formats: Readonly<Record<string, Format>> = {
  ini: { ...propertiesFormat, name: 'INI' },
  properties: propertiesFormat,
  cfg: propertiesFormat,
  conf: propertiesFormat,
  toml: { name: 'TOML', load: async () => tables },
  js: {
    name: 'JavaScript',
    load: async () => (await import('@codemirror/lang-javascript')).javascript(),
  },
  json: {
    name: 'JSON',
    load: async () => [(await import('@codemirror/lang-json')).json(), jsonDepth],
  },
  xml: { name: 'XML', load: async () => (await import('@codemirror/lang-xml')).xml() },
  yml: yaml,
  yaml,
  sh: { name: 'Shell', load: async () => StreamLanguage.define(shell) },
  dockerfile: { name: 'Dockerfile', load: async () => StreamLanguage.define(dockerFile) },
  md: {
    name: 'Markdown',
    load: async () => (await import('@codemirror/lang-markdown')).markdown(),
  },
};

export function formatFor(path: string): Format | undefined {
  const suffix = extension(path);
  return Object.hasOwn(formats, suffix) ? formats[suffix] : undefined;
}
