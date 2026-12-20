import { mount, tick } from 'svelte';
import WorkspaceShell from './WorkspaceShell.svelte';
import { disposeOnRemoval, prepare } from './workspace-mount';
import type { Action, Configuration, Runtime } from './lib/workspace/model';

declare global {
  interface Window {
    yukibotWorkspaceTabs?: Readonly<Record<string, number>>;
    yukibotWorkspaceRuntime?: Runtime;
    yukibotWorkspaceActive?: string;
  }
}

function selectTab(tab: string): void {
  const id = window.yukibotWorkspaceTabs?.[tab];
  if (id !== undefined) document.getElementById(`ng-${id}`)?.click();
}

function action(value: Action): void {
  document.querySelector<HTMLButtonElement>(`[data-workspace-action="${value}"]`)?.click();
}

export async function mountShell(
  host: HTMLElement,
  initial: Configuration,
  css: readonly string[],
  retained: () => boolean,
): Promise<void> {
  const root = await prepare(host, css);
  const instance = mount(WorkspaceShell, { target: root, props: { initial, selectTab, action } });
  const nodeBadge = document.querySelector('[data-workspace-legacy-hero] .mod-app-node-badge');
  const updateNode = () => instance.setNodeDown(nodeBadge?.classList.contains('red') ?? false);
  const observer = new MutationObserver(updateNode);
  if (nodeBadge) observer.observe(nodeBadge, { attributes: true, attributeFilter: ['class'] });
  const update = () => {
    if (window.yukibotWorkspaceRuntime) instance.update(window.yukibotWorkspaceRuntime);
  };
  const select = () => {
    if (window.yukibotWorkspaceActive) instance.select(window.yukibotWorkspaceActive);
  };
  window.addEventListener('yukibot-workspace-runtime', update);
  window.addEventListener('yukibot-workspace-active', select);
  disposeOnRemoval(
    host,
    instance,
    () => {
      window.removeEventListener('yukibot-workspace-runtime', update);
      window.removeEventListener('yukibot-workspace-active', select);
      observer.disconnect();
      delete window.yukibotWorkspaceTabs;
      delete window.yukibotWorkspaceRuntime;
      delete window.yukibotWorkspaceActive;
      document.documentElement.classList.remove('yukibot-workspace-ready');
    },
    retained,
  );
  await tick();
  if (!host.isConnected && !retained()) return;
  update();
  select();
  updateNode();
  document.documentElement.classList.add('yukibot-workspace-ready');
}
