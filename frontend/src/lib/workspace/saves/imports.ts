import { displayName, type Catalogue, type Destination, type Preview, type Row } from './catalogue';

export function instructions({ format, filenames, extensions }: Catalogue['policy']) {
  switch (format) {
    case 'world':
      return 'Choose a ZIP with level.dat at the root or inside one enclosing folder.';
    case 'archive':
      return 'Choose a permanent save ZIP containing level.dat or level-init.dat.';
    case 'terrain':
      return 'Choose a ZIP with save data, generated terrain or both. Imports need new destinations.';
    case 'packages':
      return 'Choose ' + filenames.join(' and ') + ' together.';
    case 'live':
      return 'Choose a ' + extensions.join(' or ') + ' file to send to the running server.';
  }
}

export function canReuseTerrain(preview: Preview) {
  return preview.includes_save && preview.includes_terrain && preview.matching_terrain;
}

/** Consent follows the exact target, never an archive name or a parsed save ID. */
export function reviewImport(
  rows: readonly Row[],
  preview: Preview,
  destination: Destination,
): { replacements: Row[]; conflict?: string } {
  switch (destination.kind) {
    case 'world':
      return { replacements: rows.filter((row) => row.name === destination.folder) };
    case 'files': {
      const replacements = rows.filter((row) => preview.filenames.includes(displayName(row)));
      if (new Set(replacements.map(displayName)).size !== replacements.length)
        return {
          replacements: [],
          conflict: 'This filename occurs in multiple sessions. Rename the upload first.',
        };
      return { replacements };
    }
    case 'terrain': {
      for (const row of rows) {
        if (row.world !== destination.world) continue;
        if (row.kind === 'save' && row.name === destination.save)
          return {
            replacements: [],
            conflict: 'That save already exists. Choose a new save name.',
          };
        if (row.kind === 'terrain' && preview.includes_terrain && !canReuseTerrain(preview))
          return {
            replacements: [],
            conflict: 'Generated terrain already exists for this world and cannot be replaced.',
          };
      }
      return { replacements: [] };
    }
  }
}
