import { readFile, writeFile } from 'node:fs/promises';
import Ajv from 'ajv/dist/2020.js';
import standaloneCode from 'ajv/dist/standalone/index.js';

const generated = new URL('../src/generated/', import.meta.url);
const { components } = JSON.parse(await readFile(new URL('openapi.json', generated), 'utf8'));
for (const [file, name, schema, values] of [
  [
    'installable-loaders',
    'installableLoaders',
    'MinecraftLoaderBuild',
    components.schemas.MinecraftLoaderBuild.properties.loader.enum,
  ],
  [
    'app-settings-page-sizes',
    'appSettingsPageSizes',
    'AppSettingsPageSize',
    components.schemas.AppSettingsPageSize.enum,
  ],
]) {
  if (!Array.isArray(values) || !values.length) throw new Error(`Missing ${name} enum.`);
  await writeFile(
    new URL(`${file}.ts`, generated),
    `// Generated from the ${schema} schema.\nexport const ${name} = ${JSON.stringify(values)} as const;\n`,
  );
}

const { PowerButtonStyle, BrowserIdentity, DateFormat } = components.schemas;
await writeFile(
  new URL('date-time.ts', generated),
  `// Generated from the account date and time preferences.
export const dateFormats = ${JSON.stringify(DateFormat.enum)} as const;
export const defaultDateTime = ${JSON.stringify(BrowserIdentity.properties.date_time.default)} as const;
`,
);

await writeFile(
  new URL('power-buttons.ts', generated),
  `// Generated from the account power button preferences.
export const powerButtonStyles = ${JSON.stringify(PowerButtonStyle.enum)} as const;
export const defaultPowerButtons = ${JSON.stringify(BrowserIdentity.properties.power_buttons.default)} as const;
`,
);

const chatHistoryLimit = components.schemas.ChatPreviewConversation.properties.events.maxItems;
if (!Number.isInteger(chatHistoryLimit) || chatHistoryLimit < 1)
  throw new Error('Invalid chat history limit.');
await writeFile(
  new URL('chat-history-limit.ts', generated),
  `// Generated from the ChatPreviewConversation schema.\nexport const chatHistoryLimit = ${chatHistoryLimit};\n`,
);

const gridFields = components.schemas['RecipeGridSettings-Output'].properties;
const gridBounds = Object.fromEntries(
  Object.entries(gridFields).map(([key, field]) => {
    const { minimum, maximum } = field.anyOf.find((type) => type.type === 'integer');
    if (!Number.isInteger(minimum) || !Number.isInteger(maximum) || minimum > maximum)
      throw new Error(`Invalid recipe grid bounds for ${key}.`);
    return [key, { minimum, maximum }];
  }),
);
const { ShapedRecipe, ShapelessRecipe, StackCount } = components.schemas;
const side = ShapedRecipe.properties.pattern.maxItems;
const capacity = ShapelessRecipe.properties.ingredients.maxItems;
if (side !== ShapedRecipe.properties.pattern.items.maxLength || side * side !== capacity)
  throw new Error('Unexpected recipe grid dimensions.');
const limits = { side, capacity, maxStack: StackCount.maximum, grid: gridBounds };
await writeFile(new URL('recipe-limits.json', generated), JSON.stringify(limits, null, 2) + '\n');

const definitions = {};
const contracts = {
  NotificationPayload: 'notification.schema.json',
  NotificationEvent: 'notification-event.schema.json',
  NotificationHistory: 'notification-history.schema.json',
  NotificationCenterSettings: 'notification-settings.schema.json',
  NotificationCatalog: 'notification-catalog.schema.json',
};

function addDefinition(name, definition) {
  if (
    Object.hasOwn(definitions, name) &&
    JSON.stringify(definitions[name]) !== JSON.stringify(definition)
  ) {
    throw new Error(`Conflicting notification schema: ${name}`);
  }
  definitions[name] = definition;
}

for (const [name, file] of Object.entries(contracts)) {
  const { $defs, ...schema } = JSON.parse(await readFile(new URL(file, generated), 'utf8'));
  for (const [definitionName, definition] of Object.entries($defs ?? {}))
    addDefinition(definitionName, definition);
  addDefinition(name, schema);
}

const textLimits = Object.fromEntries(
  ['message', 'title', 'details'].map((name) => {
    const property = definitions.MessageNotification.properties[name];
    const schema = property.$ref ? definitions[property.$ref.split('/').at(-1)] : property;
    const limit = (schema.anyOf?.find((option) => option.type === 'string') ?? schema).maxLength;
    if (!Number.isInteger(limit) || limit < 1)
      throw new Error(`Missing notification text limit: ${name}`);
    return [name, limit];
  }),
);
await writeFile(
  new URL('notification-text-limits.json', generated),
  JSON.stringify(textLimits, null, 2) + '\n',
);

const schemaId = 'yukibot:notifications';
const ajv = new Ajv({
  strict: false,
  validateFormats: false,
  inlineRefs: false,
  code: { source: true, esm: true },
});
ajv.addSchema({ $id: schemaId, $defs: definitions });
const validators = {
  validatePayload: 'NotificationPayload',
  validateEvent: 'NotificationEvent',
  validateHistory: 'NotificationHistory',
  validateSettings: 'NotificationCenterSettings',
  validateCatalog: 'NotificationCatalog',
  validatePresentation: 'NotificationPresentation',
  validateIdentifier: 'Identifier',
  validateMessageText: 'MessageText',
};
function definitionRefs(id, types, path = '$defs') {
  return Object.fromEntries(
    Object.entries(types).map(([name, type]) => [name, `${id}#/${path}/${type}`]),
  );
}
function hasReferences(schema) {
  return (
    schema !== null &&
    typeof schema === 'object' &&
    ('$ref' in schema || Object.values(schema).some(hasReferences))
  );
}
const references = definitionRefs(schemaId, validators);
const catalog = JSON.parse(await readFile(new URL('notification-catalog.json', generated), 'utf8'));
if (!ajv.getSchema(references.validateCatalog)(catalog))
  throw new Error(`Invalid notification catalog: ${ajv.errorsText()}`);

async function writeValidators(filename, types, references) {
  // AJV emits CommonJS references for its small Unicode helper even with ESM exports enabled.
  const code = standaloneCode(ajv, references).replaceAll(
    'require("ajv/dist/runtime/ucs2length").default',
    'unicodeLength',
  );
  if (/\brequire\(/u.test(code)) throw new Error(`Unexpected CommonJS helper in ${filename}.`);
  const header = '// Generated by tools/generate-validators.mjs.\n';
  await writeFile(
    new URL(`${filename}.js`, generated),
    header +
      "import unicodeRuntime from 'ajv/dist/runtime/ucs2length.js';\n" +
      'const unicodeLength = unicodeRuntime.default ?? unicodeRuntime;\n' +
      code +
      '\n',
  );
  await writeFile(
    new URL(`${filename}.d.ts`, generated),
    header +
      "import type { ValidateFunction } from 'ajv';\nimport type { components } from './api';\n" +
      Object.entries(types)
        .map(
          ([name, definition]) =>
            `export const ${name}: ValidateFunction<components['schemas']['${definition}']>;`,
        )
        .join('\n') +
      '\n',
  );
}

await writeValidators('notification-validators', validators, references);
for (const [file, schema, validator, type, nested = {}] of [
  ['recording', 'report', 'validateRecording', 'NetworkReportInput'],
  ['alias', 'alias-profile', 'validateAliasProfile', 'AliasProfile'],
  ['status', 'status-document', 'validateStatusDocument', 'StatusPageDocument'],
  ['frontend-preview', 'frontend-preview', 'validateFrontendPreview', 'FrontendFailurePreview'],
  [
    'home',
    'home-snapshot',
    'validateHomeSnapshot',
    'HomeSnapshot',
    { validateHomeUsage: 'HomeUsage' },
  ],
  ['monitor', 'monitor-snapshot', 'validateMonitorSnapshot', 'MonitorSnapshot'],
  ['chat', 'chat-snapshot', 'validateChatSnapshot', 'ChatSnapshot'],
  ['transfer', 'transfer-snapshot', 'validateTransferSnapshot', 'TransferSnapshot'],
  [
    'workspace',
    'workspace-snapshot',
    'validateWorkspaceSnapshot',
    'WorkspaceSnapshot',
    { validateUpdateProgress: 'UpdateProgress' },
  ],
  ['console', 'console-output', 'validateConsoleOutput', 'ConsoleOutput'],
  ['mod-feed', 'mod-feed', 'validateModFeed', 'ModPanelFeed'],
]) {
  const id = `yukibot:${file}`;
  const document = JSON.parse(await readFile(new URL(`${schema}.schema.json`, generated), 'utf8'));
  const refs = definitionRefs(id, nested);
  ajv.addSchema(document, id);
  // Share the snapshot's compiled validator with standalone events. Definitions with
  // local references need the original document as their resolution scope.
  for (const [name, key] of Object.entries(nested)) {
    const definition = document.$defs[key];
    if (!hasReferences(definition)) ajv.addSchema(definition, refs[name]);
  }
  await writeValidators(
    `${file}-validator`,
    { [validator]: type, ...nested },
    { [validator]: id, ...refs },
  );
}

const mapId = 'yukibot:map';
const mapValidators = {
  validateManifest: 'MapManifest',
  validateWorldSettings: 'MapWorldSettings',
  validatePlayers: 'MapPlayerList',
  validateAnnotation: 'MapAnnotation',
  validateAnnotations: 'MapAnnotationList',
  validateTileIndex: 'MapTileIndexResponse',
};
ajv.addSchema({ components }, mapId);
await writeValidators(
  'map-validator',
  mapValidators,
  definitionRefs(mapId, mapValidators, 'components/schemas'),
);
