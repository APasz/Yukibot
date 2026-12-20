import { mount, tick } from 'svelte';
import Chat from './Chat.svelte';
import { disposeOnRemoval, prepare } from './workspace-mount';

export async function mountChat(
  host: HTMLElement,
  nodeName: string,
  appName: string,
  css: readonly string[],
  retained: () => boolean,
): Promise<void> {
  const root = await prepare(host, css);
  const instance = mount(Chat, { target: root, props: { nodeName, appName } });
  disposeOnRemoval(host, instance, undefined, retained);
  await tick();
}
