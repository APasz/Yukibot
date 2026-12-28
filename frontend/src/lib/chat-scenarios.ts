import wideImage from './chat-wide.svg?no-inline';
import { template, type Sample, type SampleTemplate } from './chat-preview';

function text(author: string, content: string, options: Partial<Sample> = {}, delay?: number) {
  return template('Text', { ...options, author, body: { kind: 'text', content } }, delay);
}

function discord(author: string, content: string, options: Partial<Sample> = {}) {
  return text(author, content, {
    author_kind: 'discord_user',
    source: 'discord_channel',
    source_label: 'builders',
    ...options,
  });
}

function web(author: string, content: string) {
  return text(author, content, { source: 'web_session', author_kind: 'web_user' });
}

function factorio(): SampleTemplate[] {
  const app = { app_name: 'Factorio', app_color: '#e5a65d' };
  return [
    template('App started', app),
    template('Join', app),
    text('Yoko', 'The labs need **red science**.', app),
    text('Taylor', 'The belt is running.', app),
    template('Research', app),
    template('Achievement', app),
  ];
}

export const scenarios = {
  Minecraft: [
    template('Join'),
    text('Yoko', 'I found a village.'),
    text('Yoko', 'Meet me at **-102, 64, 217**.'),
    text('Taylor', 'On my way!'),
    template('Advancement'),
    template('Death'),
    template('Leave'),
  ],
  Factorio: factorio(),
  Discord: [
    discord('Taylor', 'Is the bridge ready?'),
    discord('Taylor', 'I can bring more stone.'),
    discord('Yoko', 'Yes, we finished it.', {
      reference: { kind: 'reply', author: 'Taylor', content: 'Is the bridge ready?' },
    }),
    discord('Yoko', 'Here is the route.', {
      source_label: 'trading',
      reference: { kind: 'forward', author: 'Sam', content: 'Follow the **east** road.' },
    }),
    web('Sam', 'See you there.'),
  ],
  'Chat colours': [
    template('Join'),
    discord('Taylor', 'Meet at the west gate?', { author_color: '#25175b' }),
    web('Sam', 'On my way.'),
    template('Advancement'),
    template('Research'),
    template('Death'),
    template('PVP kill'),
    template('Leave'),
    template('Game event', {
      body: { kind: 'event', label: 'Autosave', severity: 'info', detail: 'World saved.' },
    }),
    template('Maintenance warning'),
    template('Maintenance started'),
    template('App crashed'),
  ],
  Maintenance: [
    template('Maintenance warning'),
    text('Taylor', 'Saving now.'),
    template('App stopped', {}, 890),
    template('Maintenance started'),
    template('Maintenance completed', {}, 300),
    template('App started'),
  ],
  'App failures': [
    template('App started'),
    template('Unexpected stop'),
    template('App started'),
    template('App crashed'),
    template('Bot error'),
  ],
} satisfies Record<string, SampleTemplate[]>;

export const edgeCases = {
  'Long names and text': [
    discord('VeryLongDisplayName'.repeat(5), 'A'.repeat(300), {
      source_label: 'very-long-channel-name-'.repeat(4),
    }),
  ],
  'Unicode and emoji': [
    text('ゆき ❄️', 'こんにちは世界！ 🐈‍⬛ 👩🏽‍🚀 🇦🇺'),
    text('سارة', 'مرحبا بالعالم · café · cafe\u0301'),
  ],
  'Multiline and nested formatting': [
    discord('Taylor', '# Build list\n- **Stone**\n- *Glass*\n\n> Check the ||**hidden** door||.'),
    discord('Taylor', '```\n/tp @s 120 65 -44\n```'),
  ],
  'Missing avatars': [discord('Taylor', 'No Discord avatar.'), web('Sam', 'No web avatar.')],
  'Oversized attachment': [
    discord('Taylor', 'Full map', {
      attachment_url: new URL(wideImage, window.location.origin).href,
      attachment_name: 'world-map-4096x1024.svg',
    }),
  ],
  'Timing and grouping': [
    text('Yoko', 'Starting a new group.'),
    text('Yoko', 'Same second.', {}, 0),
    text('Yoko', 'Two minutes later.', {}, 120),
    text('Yoko', 'Two minutes and one second later.', {}, 121),
  ],
} satisfies Record<string, SampleTemplate[]>;

export const catalogue = { ...scenarios, ...edgeCases };
export type Scenario = keyof typeof catalogue;
