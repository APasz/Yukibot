import type { InstancePath } from '../lib/workspace/api';

export const labelModes = ['All', 'Players', 'Selected'] as const;
interface Preferences {
  pinned: boolean;
  labels: (typeof labelModes)[number];
  snap: boolean;
}

const defaults: Preferences = { pinned: false, labels: 'All', snap: true };

export class MapPreferences {
  readonly key: string;
  data = $state.raw(defaults);
  warning = $state('');

  constructor(user: string, path: InstancePath) {
    this.key = 'yukibot.map.v1.' + JSON.stringify([user, path.node_name, path.app_name]);
    this.reload();
  }

  reload() {
    try {
      const raw = localStorage.getItem(this.key);
      const data: Preferences = raw === null ? defaults : JSON.parse(raw);
      if (
        !data ||
        typeof data.pinned !== 'boolean' ||
        typeof data.snap !== 'boolean' ||
        !labelModes.includes(data.labels)
      )
        throw new Error('Invalid map preferences.');
      this.data = data;
      this.warning = '';
    } catch {
      this.warning = 'Could not load map preferences.';
    }
  }

  update(change: Partial<Preferences>) {
    this.data = { ...this.data, ...change };
    try {
      localStorage.setItem(this.key, JSON.stringify(this.data));
      this.warning = '';
    } catch {
      this.warning = 'Map preferences will only apply in this tab.';
    }
  }
}
