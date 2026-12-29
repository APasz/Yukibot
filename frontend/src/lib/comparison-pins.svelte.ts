import { onDestroy } from 'svelte';
import { restoreFocus } from './CalculatorDialog.svelte';
import { movePin, togglePin } from './comparisons';
import { trackRowDrag } from './row-drag';
import { saveSettings } from './user-settings-api';
import type { SettingsSaved, UserSettings, UserSettingsProfile } from './user-settings';

export type PinKey = 'pinned_currencies' | 'pinned_drink_units';
export type PinCode<Key extends PinKey> = UserSettings[Key][number];
export type ComparisonPins<Key extends PinKey> = ReturnType<typeof comparisonPins<Key>>;

/** Keep account writes and drag order independent of live calculator inputs. */
export function comparisonPins<Key extends PinKey>(
  key: Key,
  options: {
    profile: () => UserSettingsProfile | undefined;
    reload: () => Promise<void>;
    saved: () => SettingsSaved | undefined;
    source?: () => PinCode<Key> | undefined;
  },
) {
  type Code = PinCode<Key>;
  let profile = $derived(options.profile());
  let failure = $state.raw<unknown>();
  let saving = $state<Code>();
  let reloading = $state(false);
  let drag = $state<{ from: number; over?: number; cancel: () => void }>();
  const busy = $derived(saving !== undefined || reloading);
  const disabled = $derived(busy || !!failure);
  const pins = $derived<readonly Code[]>(profile?.values[key] ?? []);
  const source = $derived(options.source?.());
  const visible = $derived(source === undefined ? pins : pins.filter((code) => code !== source));

  async function save(code: Code, next: Code[]) {
    if (!profile || disabled || drag) return;
    const { values, revision } = profile;
    const focus = document.activeElement;
    const section = focus?.closest('tbody');
    const index = visible.indexOf(code);
    saving = code;
    try {
      const saved = await saveSettings(
        { revision, values: { ...values, [key]: next } },
        options.saved(),
      );
      profile = saved.profile;
    } catch (error) {
      failure = error;
    } finally {
      saving = undefined;
    }
    if (failure) return;
    await restoreFocus(focus);
    // In the compact table, unpinning can remove the focused row.
    if (section && !focus?.isConnected && index >= 0) {
      const controls = section.querySelectorAll('button[aria-pressed]');
      await restoreFocus(controls.item(Math.min(index, controls.length - 1)));
    }
  }

  async function reload() {
    if (busy) return;
    reloading = true;
    try {
      await options.reload();
      failure = undefined;
    } catch (error) {
      failure = error;
    } finally {
      reloading = false;
    }
  }

  function reorder(from: number, to: number) {
    const code = visible[from];
    if (!code || !visible[to] || from === to) return;
    void save(code, movePin(pins, from, to, source));
  }

  function startDrag(event: PointerEvent & { currentTarget: HTMLTableRowElement }, from: number) {
    if (drag || disabled || !event.isPrimary || event.button !== 0) return;
    if (event.target instanceof Element && event.target.closest('button, td span')) return;
    const cancel = trackRowDrag(event, {
      viewport: event.currentTarget.closest('.dialog-body'),
      count: visible.length,
      preview: (over) => {
        if (drag) drag.over = over;
      },
      finish: (to) => {
        drag = undefined;
        if (to !== undefined) reorder(from, to);
      },
    });
    drag = { from, cancel };
  }

  function cancel() {
    drag?.cancel();
  }
  onDestroy(cancel);

  return {
    get busy() {
      return busy;
    },
    get disabled() {
      return disabled;
    },
    get saving() {
      return saving;
    },
    get failure() {
      return failure;
    },
    get visible() {
      return visible;
    },
    get drag() {
      return drag;
    },
    reload,
    startDrag,
    cancel,
    reorder,
    toggle(code: Code) {
      void save(code, togglePin(pins, code));
    },
  };
}
