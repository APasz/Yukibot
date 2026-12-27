import { createContext } from 'svelte';
import type { Attachment } from 'svelte/attachments';
import { NotificationCenter, type NotificationStorage } from './center';

export const [useNotificationCenter, provideNotificationCenter] =
  createContext<() => NotificationCenter>();

/** Register the sticky action bar for the active page or its containing dialog. */
export const [useNotificationBar, provideNotificationBar] =
  createContext<Attachment<HTMLElement>>();

const centers = new Map<string | null, NotificationCenter>();
const tabStorage: NotificationStorage = {
  getItem: (key) => sessionStorage.getItem(key),
  setItem: (key, value) => sessionStorage.setItem(key, value),
};

/** One center per account in this document; only recent history survives a full navigation. */
export function notificationsFor(ownerId: string | null): NotificationCenter {
  let center = centers.get(ownerId);
  if (!center) {
    center = new NotificationCenter({ ownerId, storage: tabStorage });
    centers.set(ownerId, center);
  }
  return center;
}
