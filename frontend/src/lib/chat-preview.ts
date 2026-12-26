import type { components } from '../generated/api';
import { randomId } from './id';

type Schema = components['schemas'];
export type PreviewEvent = Schema['ChatPreview'];
export type PreviewResult = Schema['ChatPreviewResult'];
export type Sample = Omit<PreviewEvent, 'id' | 'timestamp'>;
type Body = Sample['body'];
type Progress = Schema['GameProgressKind'];

export const sources = {
  app: 'Game',
  discord_channel: 'Discord',
  discord_tts: 'Discord TTS',
  web_session: 'Web',
  system: 'System',
} satisfies Record<Sample['source'], string>;

export const authors = {
  game_player: 'Player',
  discord_user: 'Discord user',
  web_user: 'Web user',
  system: 'System',
} satisfies Record<Sample['author_kind'], string>;

export const severities = {
  info: 'Information',
  warning: 'Warning',
  error: 'Error',
} satisfies Record<Schema['RelayNoticeSeverity'], string>;

export const targets = {
  system: 'System',
  bot: 'Bot',
  voice: 'Voice',
} satisfies Record<Schema['RestartTarget'], string>;

export type Reference = 'none' | Schema['PreviewReference']['kind'];

export const references = {
  none: 'None',
  reply: 'Reply',
  forward: 'Forward',
} satisfies Record<Reference, string>;

const appLifecycle = { kind: 'app', with_embed: true } as const;

function progress(progress: Progress, label: string, title: string): Schema['PreviewProgress'] {
  return { kind: 'progress', progress, label, title, with_embed: true };
}

export const samples = {
  Text: { kind: 'text', content: 'Hello **world**! Check the ||secret|| room.' },
  Embed: { kind: 'embed', title: 'Advancement', description: 'Stone Age' },
  Join: { kind: 'session', action: 'joined' },
  Leave: { kind: 'session', action: 'left' },
  Death: { kind: 'death', cause: 'pve', detail: 'died to a skeleton' },
  'PVP kill': { kind: 'death', cause: 'pvp', detail: 'was killed by Taylor' },
  Advancement: progress('advancement', 'Advancement', 'Stone Age'),
  Goal: progress('goal', 'Goal', 'Acquire Hardware'),
  Challenge: progress('challenge', 'Challenge', 'How Did We Get Here?'),
  Achievement: progress('achievement', 'Achievement', 'Getting Started'),
  Research: progress('research', 'Research', 'Automation'),
  'Game event': {
    kind: 'event',
    label: 'Blood moon',
    detail: 'The horde is approaching.',
    severity: 'warning',
  },
  'App started': { ...appLifecycle, state: 'started' },
  'App stopped': { ...appLifecycle, state: 'stopped', uptime: 3720 },
  'Unexpected stop': {
    ...appLifecycle,
    state: 'unexpected_stop',
    summary: 'Process exited',
  },
  'App crashed': { ...appLifecycle, state: 'crashed', summary: 'Out of memory' },
  'Maintenance warning': {
    kind: 'maintenance',
    stage: 'warning',
    target: 'system',
    minutes: 15,
  },
  'Maintenance started': {
    kind: 'maintenance',
    stage: 'executing',
    target: 'system',
    scheduled_time: '04:00',
  },
  'Maintenance completed': {
    kind: 'maintenance',
    stage: 'completed',
    target: 'system',
    scheduled_time: '04:05',
  },
  'Bot started': { kind: 'bot', stage: 'started', debug: true },
  'Bot stopping': { kind: 'bot', stage: 'stopping', debug: false, uptime: 7200 },
  'Bot error': {
    kind: 'bot',
    stage: 'error',
    debug: false,
    summary: 'Connection timed out',
  },
} satisfies Record<string, Body>;

export type Preset = keyof typeof samples;

export function sampleFor(preset: Preset): Sample {
  const body = { ...samples[preset] };
  const system =
    body.kind === 'app' ||
    body.kind === 'bot' ||
    body.kind === 'maintenance' ||
    body.kind === 'event' ||
    (body.kind === 'progress' && body.progress === 'research');
  return {
    app_name: 'Minecraft Alpha',
    app_color: '#ac91ff',
    source: body.kind === 'bot' || body.kind === 'maintenance' ? 'system' : 'app',
    author_kind: system ? 'system' : 'game_player',
    author: system ? 'System' : 'Yoko',
    body,
  };
}

export type SampleTemplate = {
  preset: Preset;
  sample: Sample;
  delay: number;
};

export type Entry = SampleTemplate & { id: string };

export function template(
  preset: Preset,
  overrides: Partial<Sample> = {},
  delay = 10,
): SampleTemplate {
  return { preset, sample: { ...sampleFor(preset), ...overrides }, delay };
}

const defaultText = template('Text');

export function newEntry(source = defaultText): Entry {
  return { ...structuredClone(source), id: randomId() };
}

export function changePreset(entry: Entry, preset: Preset) {
  const next = sampleFor(preset);
  const previous = sampleFor(entry.preset);
  entry.preset = preset;
  const { sample } = entry;
  sample.body = next.body;
  if (sample.author === previous.author) sample.author = next.author;
  if (sample.author_kind === previous.author_kind) sample.author_kind = next.author_kind;
  if (sample.source === previous.source) sample.source = next.source;
}

export function previewEvents(entries: readonly Entry[], start: number): PreviewEvent[] {
  let timestamp = start;
  return entries.map(({ id, sample, delay }, index) => {
    if (index) {
      if (!Number.isInteger(delay) || delay < 0)
        throw new RangeError(`Event ${index + 1} — Enter a gap of zero or more whole seconds.`);
      timestamp += delay;
    }
    return {
      ...sample,
      id,
      timestamp,
      source_label: sample.source === 'discord_channel' ? sample.source_label : null,
      link_label: sample.link_url ? sample.link_label : null,
      attachment_name: sample.attachment_url ? sample.attachment_name : null,
    };
  });
}

export type Rendered = {
  signatures: readonly string[];
  results: readonly PreviewResult[];
};

export const emptyPreview: Rendered = { signatures: [], results: [] };

/** Grouping depends on one preceding event. Keep that context and refresh the successor. */
export function renderPlan(events: PreviewEvent[], previous: Rendered) {
  const signatures = events.map((event) => JSON.stringify(event));
  let first = 0;
  while (first < events.length && signatures[first] === previous.signatures[first]) first++;
  const offset = Math.max(0, first - 1);
  let end = events.length;
  let resume = previous.signatures.length;
  // A zero-gap insertion or deletion can shift an otherwise unchanged suffix.
  while (end > first && resume > first && signatures[end - 1] === previous.signatures[resume - 1]) {
    end--;
    resume--;
  }
  if (end < events.length) {
    end++;
    resume++;
  }
  const batch = first === events.length ? [] : events.slice(offset, end);
  return {
    batch,
    offset,
    merge(rendered: PreviewResult[]): Rendered {
      if (
        rendered.length !== batch.length ||
        rendered.some((row, i) => row.message.id !== batch[i]?.id)
      )
        throw new Error('The preview response does not match the requested events.');
      if (!batch.length && signatures.length === previous.signatures.length) return previous;
      return {
        signatures,
        results: [
          ...previous.results.slice(0, first),
          ...rendered.slice(first - offset),
          ...previous.results.slice(resume),
        ],
      };
    },
  };
}
