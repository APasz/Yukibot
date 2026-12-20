import { describe, expect, it } from 'vitest';
import {
  changes,
  controls,
  mergeSaved,
  setProvider,
  type Properties,
  type Values,
} from './properties';

const values: Values = {
  friendly_name: 'Example',
  notes: null,
  title_font_preset: 'auto',
  lifecycle_notice_started: true,
  lifecycle_notice_stopped: true,
  lifecycle_notice_crashed: true,
  relay_notice_player_session: false,
  relay_notice_player_death: null,
  relay_notice_progress: true,
  rcon_requires_online_players: false,
  running_cpu_points: 3,
  running_ram_points: 5,
  startup_cpu_points: null,
  startup_ram_points: 8,
  disabled_activity_provider_ids: ['time', 'day'],
};
const config: Properties = {
  values,
  revision: '1',
  title_style: null,
  fonts: { auto: 'Auto' },
  name_limit: 80,
  providers: { time: 'Game time', day: 'Day' },
  token: null,
  enabled: true,
  running: false,
  can_delete: false,
  can_migrate: null,
  node_url: '/',
  progress_label: 'Milestones',
  advancement_label: null,
};

describe('property drafts', () => {
  it('distinguishes disabled notices, unsupported notices and relay controls', () => {
    const { notices, relay } = controls(config);
    expect(notices.map((n) => n.label)).toEqual([
      'Server started',
      'Server stopped',
      'Unexpected stop',
      'Join / leave',
      'Milestones',
    ]);
    expect(relay.map((n) => n.key)).toEqual(['rcon_requires_online_players']);
  });

  it('reviews and reverts individual providers regardless of selection order', () => {
    const draft = { ...values };
    setProvider(draft, 'time', true);
    setProvider(draft, 'day', true);
    const edits = changes(config, draft);
    expect(edits.map((edit) => edit.label)).toEqual(['Game time', 'Day']);
    edits[1]!.undo();
    expect(draft.disabled_activity_provider_ids).toEqual(['day']);
    edits[0]!.undo();
    expect(changes(config, draft)).toEqual([]);
    expect(values.disabled_activity_provider_ids).toEqual(['time', 'day']);
  });

  it('handles repeated provider changes without duplicating disabled IDs', () => {
    const draft = { ...values };
    setProvider(draft, 'day', false);
    expect(draft.disabled_activity_provider_ids).toBe(values.disabled_activity_provider_ids);
    setProvider(draft, 'day', true);
    setProvider(draft, 'day', true);
    expect(draft.disabled_activity_provider_ids).toEqual(['time']);
  });

  it('labels linked startup overrides', () => {
    const draft = { ...values, startup_ram_points: null };
    expect(changes(config, draft)).toMatchObject([
      { label: 'Startup RAM', before: '8', after: 'Linked' },
    ]);
  });

  it('keeps edits made during a save while accepting normalized fields', () => {
    const sent = { ...values, friendly_name: ' First ', notes: ' Details ', startup_ram_points: 5 };
    const draft = { ...sent, friendly_name: 'Second', disabled_activity_provider_ids: ['time'] };
    const saved = { ...sent, friendly_name: 'First', notes: 'Details', startup_ram_points: null };
    expect(mergeSaved(draft, sent, saved)).toEqual({
      ...saved,
      friendly_name: 'Second',
      disabled_activity_provider_ids: ['time'],
    });
  });
});
