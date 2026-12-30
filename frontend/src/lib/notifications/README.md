# Svelte notification core

`AppShell` mounts one `NotificationHost` for the current account. Get that same center with `notificationsFor(identity.user_id)`. Use `null` for signed-out pages. Application feedback and [file transfers](../../../APP_SHELL.md#file-transfers) use the shared center. Pages with sample identities set `liveTransfers={false}` during previews. The toast simulator uses its own center and storage key.

```ts
import { notificationsFor } from './lib/notifications';

const notifications = notificationsFor(identity.user_id);
notifications.notify({ message: 'Settings saved.', tone: 'positive' });

const operation = notifications.operation({
  message: 'Installing…',
  context: { node: 'Yuki', app: 'Sample app', operation_id: 'install:123' },
});
operation.update({ progress: { kind: 'determinate', value: 0.5 } });
operation.finish('succeeded', 'Installation complete.');
```

`notify()` and `operation()` return stable handles with `id`, `update()`, and `dismiss()`, with patches typed for their notification kind. Operations also expose `finish()`. `track(promise, { running, succeeded, failed })` validates its messages up front and preserves the task result or original rejection even if its history entry is cleared. Dismissal hides delivery; subsequent updates still change retained history. Cancellation belongs to an explicitly registered action.

## Delivery

Give an operation a short title identifying the task or file. Use the message for the current stage, outcome or actionable failure. The card displays progress separately, so leave counters and percentages out of the message.

For frequent counters, use `center.updateProgress(id, progress)` on a running operation. Use `center.updateProgressBatch([{ id, progress }, …])` for a sample covering several operations. Both keep actions and timers intact and save the latest counters on the next history write or page exit. Use `operation.update()` for changes to the message, phase or controls.

- Bottom-center at every viewport size; three visible cards, fifty queued, priority followed by creation order. Overflow is archived with an `overflow` status.
- Default timings, priorities, and announcement roles come from the Python notification policy. Running operations and failures persist; success, information, and warnings expire. Timed delivery always hides the close button; persistent delivery includes one unless explicitly disabled while an action remains available.
- Delivery timers run only while a card is visible. Hover, keyboard focus, pending commands, open history, hidden documents and an unmounted host pause them. The host announces queued messages when they appear. Progress updates do not repeat the announcement.
- For a server cooldown, pass `{ remainingSeconds, totalSeconds, format }` as the `ErrorToast` message. The countdown runs even when the card is queued or delivery timers pause. The card closes at zero. The top bar shows the fraction of the wait that remains. It moves continuously or, with reduced motion, once per second. History keeps the original message.
- An explicit `id` updates one entry. A `group_key` coalesces active local messages of the same kind, scope, and context, increments occurrences, and restarts its timeout.
- Producers handling external error text can use `truncateMessage()` to fit the generated message limit with a visible ellipsis. Direct notification input remains strictly validated. `textLimits` exposes the generated message, title, and details bounds.
- Scopes are `global`, `page` with a path, or `dialog` with an ID. The owner of a page/dialog calls `clearScope(scope)` when it closes. Scope IDs do not automatically attach notifications to DOM elements.
- Updating a dismissed, expired, or restored entry leaves it archived. Use a new notification ID for a new local delivery. A backend event can explicitly request `resurface`.

## Developer customization

`configure()` accepts typed center settings: placement, density, visible/queued limits, and history bounds. These are developer settings; there is no user preference UI. Six placements are supported, with one consistent default for phones and desktops.

Use `registerPreset(name, presentation)` for shared behaviour, then specify `preset` on a notification. Built-ins are `default`, `detailed`, `persistent`, and `quiet`. Resolution is per-notification overrides → named preset → shared policy and center density. Replacing a preset requires `replace = true` and applies to subsequent notifications/updates.

Presentation separates layout, lifetime, and colour:

- `variant: null` selects **Status** for transient messages without actions or expandable details, and **Console** for interactive messages, persistent delivery, and running operations. Explicit `status` and `console` overrides are supported; Status requires a timeout and cannot contain actions or expandable details.
- Both variants show the title or message beside the tone icon, with optional node and app context beneath. Status uses a thin countdown rail. Console adds a thicker rail and attached controls. Multiple actions share a separate row on narrow screens.
- Persistent operations use the top rail for progress. Timed cards reserve it for the countdown and hide the close button. Timed operations and history show progress below the message.
- Progress updates and completion retain the card identity. Completed operations without remaining actions or details automatically become Status when no explicit variant overrides that choice.
- `color: null` inherits the preset, defaulting to `semantic`: success, warning, error, and info use the shared tone palette; ongoing operations use the accent. `accent` explicitly uses the configured accent for every tone. These choices are independent of priority and live announcement roles.

`NotificationHost` accepts an optional typed `content` Svelte snippet with the `NotificationView`. `AppShell` forwards `notificationContent`, and accepts a `notificationCenter` override for isolated surfaces. The host retains common actions, dismissal, and countdown rendering around custom content. CSS variables customise `--notification-width`, `--notification-gap`, `--notification-inset`, `--notification-padding`, `--notification-radius`, `--notification-background`, `--notification-accent` (defaults to `--mod-accent`), and `--notification-console-rail-height` (defaults to `5px`). Header tints and readable action text derive from the resolved tone; semantic colours use the shared palette, while ongoing operations and explicit accent mode use `--notification-accent`. Set variables globally or through the host's `style` prop; the host moves into the active modal/body to avoid clipping and inert controls. Its optional `onBottomInsetChange` callback reports the measured bottom stack clearance; `AppShell` reserves that scroll space so persistent toasts cannot trap controls at the bottom of a page.

The default inset and gap between toasts are both 4px. Toasts fill the safe viewport width when the configured width and both insets no longer fit (below 428px without a scrollbar). Centred stacks account for the page scrollbar. Drawers can reserve space with `--notification-top-offset` and `--notification-bottom-offset`.

Use `<Dialog reserveNotifications>` to keep modal actions clear of top or bottom toasts. This reserves the measured stack clearance on the active edge and caps the stack at `40dvh` via `--notification-max-height` while the host is inside the dialog.

Bottom toasts sit just above the active action bar when it would overlap them. Otherwise they stay at the screen edge. In a workspace tab or drawer, call `const bar = useNotificationBar()` during setup and attach it with `{@attach active ? bar : undefined}` or `{@attach bar}` for an always-active drawer. Pages that own their shell can pass the bound element as `<AppShell {actionBar}>`. Page-level `.save-bar` elements reserve scroll space automatically. Other sticky bars can use `var(--notification-clearance, 0px)` as space before the bar.

Entrance, exit, and stack movement respect reduced motion. Toasts enter from the edge nearest their placement. Stack movement preserves text size, and the scroll boundary leaves room for entrances and shadows. CSS animates the rail without per-frame JavaScript. With reduced motion, delivery timeouts and indeterminate progress stay static. Only mounted cooldown cards subscribe to second-by-second updates. A local update sequence restarts the delivery timeout even when wall-clock timestamps do not advance. Stored history from before these presentation fields is upgraded with their shared defaults. Malformed or oversized history is rejected before attempting that upgrade.

## Actions

Register commands locally, then reference their identifier in serializable notification data. Backend payloads never contain callbacks or executable markup.

```ts
const unregister = notifications.registerAction('settings.undo', async (notification) => {
  await undoSettings(notification.notification.context.operation_id);
});
notifications.notify({
  message: 'Settings saved.',
  actions: [{ kind: 'command', id: 'settings.undo', label: 'Undo', dismiss_on_success: true }],
});
// Unregister when the handler's owning surface is destroyed.
```

Commands guard duplicate invocations, pause expiry while running, and expose errors on the card. Unregistered commands are disabled on toasts and hidden in history, with an explanation in expanded details. Link actions accept local paths and HTTP(S) URLs, with an explicit `new_tab` flag. All content renders as text; custom rendering stays in trusted Svelte snippets.

`retryNotices(() => center, 'page-name')` owns persistent, dismissible Retry toasts and their command registrations for a Svelte page. Call `show(key, message, retry)` on failure and `clear(key)` only after recovery or a change of context. Repeated failures update the same entry, including after dismissal, so background polling does not replay a dismissed error even when its history is cleared. Clearing it permits a fresh notice and command for the next failure; earlier history cannot invoke the later recovery action. Page destruction dismisses its notices and unregisters its actions. Retry callbacks can handle errors themselves; recovery controls dismiss explicitly rather than assuming a resolved promise succeeded.

Inside AppShell, mount [ErrorToast](./ErrorToast.svelte) while a request error applies. Removing it dismisses the toast. Supply a retry callback to keep recovery available after dismissal. Long errors open under **Details**. Use [FieldError](../FieldError.svelte) with `aria-invalid` and `aria-describedby` for input errors. Reserve inline notices for unavailable content or decisions that need context.

## Recovery

Use `provideRecovery(() => identity?.user_id ?? null)` once during page setup. Descendants call `useRecovery()` to join the same notification. It lists affected views, keeps diagnostics under **Details** and clears when the last failure resolves. Repeated connection attempts respect dismissal. A newly failed load can reopen the notification because it needs manual intervention.

- Spread `recovery.stream('Console')` into the options for `watchLive` or `livePanel`. The next valid update, a tab switch or stream closure removes that retry.
- Use [resource](../resource.svelte.ts) for reactive reads such as log previews. Pass a label, a function that checks whether the view is active, and a loader that forwards the supplied signal to the API. The helper cancels obsolete requests, bounds each read and ignores duplicate retries while loading.
- For forms with their own draft lifecycle, register the initial read during component setup with `const notice = recovery.load('Properties', load)`. Call `notice.failed(cause)` on failure and `notice.clear()` on success or when the view closes. Destruction unregisters the read automatically.
- **Retry** runs each pending callback. Only register stream connections and reads that are safe to repeat. Keep validation failures and mutations with their controls.
- **Connection interrupted** and **Unable to load** warn after the first manual retry repeats a failure. If the next manual retry returns the same message and HTTP status for that same source, the browser reloads the current page once. Automatic reconnects and offline attempts never count. Going offline clears reload warnings and keeps the page open. Recovery, a different error or closing the view resets that source.
- Return the request promise so the button stays busy until the result arrives. Return `undefined` if the retry did no work. Use `'deferred'` only when a reactive read will report back through `failed` or `clear`.

## History and backend boundary

Recent history defaults to 100 entries for 24 hours in `sessionStorage`, partitioned by account and browser tab. Reload/navigation restores history without replaying toasts, commands, or operations. Resolved presentation is stored so archived entries survive changes to developer presets. Writes coalesce over 100 ms and flush on page exit, document hiding, and renderer detachment. A custom host must call `flushHistory()` before leaving. Storage failure does not interrupt delivery and is exposed in history. The snapshot's `active` list includes all visible and queued deliveries independently of the bounded `history` window; the drawer combines both without duplicates. Active entries remain when clearing history; dismiss them separately. Detaching the renderer closes history and clears its delivery pause.

The header opens a side drawer on desktop and an almost full-screen panel on phones. Floating toasts and their timers pause while it is open. Rows group by arrival day and retain their order as operations update; new arrivals wait behind a count button until requested. Relative arrival times expand to exact timestamps alongside full messages and diagnostic details. Delivery statuses stay internal; operation outcomes use human-readable labels. The options menu separates clearing past notifications from dismissing active toasts, which never cancels their tasks.

Python owns the contracts in `web_api/notification_models.py`. `pnpm api:generate` exports TypeScript definitions, JSON schemas, the shared policy catalog, and precompiled validators. Both backend producers and browser ingestion validate those contracts; the browser runs precompiled validators without `eval` or `new Function`. The same generation step precompiles the Network and Aliases draft validators.

`center.acceptEvent(unknown)` accepts version 1 `upsert` and `dismiss` envelopes. An upsert contains a complete notification plus `owner_id`, stable notification `id`, unique `event_id`, and increasing `revision`. Duplicate events and stale revisions are ignored; owner mismatch and invalid payloads throw. Dismissal requires a known notification; adapters must send its initial upsert first. Revisions retained in history continue rejecting stale updates after reload. Deduplication is bounded by retained history; a future reconnect adapter must reconcile a current snapshot rather than replay an unbounded event log.

The [transfer adapter](../transfers.ts) reconciles an account-specific stream of typed snapshots through `operation()`. Byte progress renders separately from the announced message. When access ends, `center.suspend(id)` keeps the last known state in history. On reconnect, `resumeRestored` can reactivate a restored card for a known transfer while respecting explicit dismissals. Dismissing a card never sends a cancellation. The stream carries transfer state only. General notification events still have no live transport.

In `INDEV`, root users can open **Utilities → Dev Previews → Toast previews** to test messages, simulated uploads and downloads, operations, grouping, queues, actions, modal layering, simulated backend events and history. Legacy toast URLs redirect to `/mod-web/dev/notifications`.
