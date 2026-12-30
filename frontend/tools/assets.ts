import { promisify } from 'node:util';
import { brotliCompress, constants, gzip } from 'node:zlib';
import type { Plugin, Rollup } from 'vite';

const compressBrotli = promisify(brotliCompress);
const compressGzip = promisify(gzip);
const brotliQuality = 10;

function option<T extends string>(name: string, values: readonly [T, ...T[]]): T {
  const value = process.env[name] ?? values[0];
  const choice = values.find((candidate) => candidate === value);
  if (!choice) throw new Error(`${name} must be one of ${values.join(', ')}.`);
  return choice;
}

/** Only static dependencies belong in a page's preload list. Keep optional panels lazy. */
function pageDependencies(bundle: Rollup.OutputBundle): Record<string, string[]> {
  const pages: Record<string, string[]> = {};
  for (const page of Object.values(bundle)) {
    if (page.type !== 'chunk' || !page.isDynamicEntry) continue;
    const assets = new Set<string>();
    function visit(path: string) {
      const chunk = bundle[path];
      if (chunk?.type !== 'chunk' || chunk.isEntry || assets.has(path)) return;
      assets.add(path);
      chunk.imports.forEach(visit);
      chunk.viteMetadata?.importedCss.forEach((css) => assets.add(css));
    }
    visit(page.fileName);
    pages[page.name] = [...assets];
  }
  return pages;
}

export function frontendAssets(): Plugin {
  const compression = option('YUKIBOT_ASSET_COMPRESSION', ['both', 'gzip', 'none']);
  const preload = option('YUKIBOT_PRELOAD', ['all', 'assets', 'none']);
  return {
    name: 'frontend-assets',
    apply: 'build',
    enforce: 'post',
    generateBundle: {
      // Vite finalises dynamic imports in its own generateBundle hook.
      order: 'post',
      async handler(_, bundle) {
        const pages = preload === 'none' ? {} : pageDependencies(bundle);
        const encoded: string[] = [];
        if (compression !== 'none') {
          const scriptsAndStyles = Object.values(bundle).filter((file) =>
            /^assets\/.*\.(?:js|css)$/.test(file.fileName),
          );
          await Promise.all(
            scriptsAndStyles.map(async (file) => {
              const input = file.type === 'chunk' ? file.code : file.source;
              const size = Buffer.byteLength(input);
              const emit = (extension: 'gz' | 'br', source: Buffer) => {
                if (source.length >= size) return;
                const name = `${file.fileName}.${extension}`;
                this.emitFile({ type: 'asset', fileName: `encoded/${name}`, source });
                encoded.push(name.slice('assets/'.length));
              };
              emit('gz', await compressGzip(input, { level: constants.Z_BEST_COMPRESSION }));
              if (compression === 'both')
                emit(
                  'br',
                  await compressBrotli(input, {
                    params: { [constants.BROTLI_PARAM_QUALITY]: brotliQuality },
                  }),
                );
            }),
          );
        }
        // Partial deployments can leave old files in place, even when an option is disabled.
        this.emitFile({
          type: 'asset',
          fileName: 'asset-manifest.json',
          source: JSON.stringify({
            configuration: preload === 'all',
            pages,
            encoded: encoded.sort(),
          }),
        });
      },
    },
  };
}
