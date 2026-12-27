import { mount, tick, unmount } from 'svelte';
import Application from './Application.svelte';
import { resolvePage, STATUS_DOCUMENT_ID } from './lib/pages';
import { readFrontendFailurePreview } from './lib/frontend-failure';
import { clearRecoveryAttempt } from './lib/status';
import './style.css';

const pageLoaders = {
  monitor: () => import('./Monitor.svelte'),
  chat: () => import('./Chat.svelte'),
  workspace: () => import('./Workspace.svelte'),
  artwork: () => import('./Workspace.svelte'),
  home: () => import('./Home.svelte'),
  previews: () => import('./NoticePreviews.svelte'),
  'dev-previews': () => import('./DevPreviews.svelte'),
  status: () => import('./ErrorPage.svelte'),
  'notification-preview': () => import('./NotificationPreviews.svelte'),
  'chat-preview': () => import('./ChatPreview.svelte'),
  about: () => import('./About.svelte'),
  aliases: () => import('./Aliases.svelte'),
  installer: () => import('./AppInstaller.svelte'),
  mirrors: () => import('./Mirrors.svelte'),
  network: () => import('./App.svelte'),
  signin: () => import('./Signin.svelte'),
  settings: () => import('./Settings.svelte'),
};
async function start(): Promise<void> {
  const boot = window.yukibotBoot;
  let application: ReturnType<typeof mount> | undefined;
  let fatal = false;
  const onfatal = (): void => {
    fatal = true;
  };
  try {
    if (!boot) throw new Error('The frontend startup guard is missing.');
    const target = document.getElementById('app');
    if (!target) throw new Error('The application root is missing.');
    const preview = readFrontendFailurePreview();
    if (preview?.phase === 'startup')
      throw new Error('Dev preview simulated a frontend startup failure.');
    if (preview?.phase === 'chunk') {
      const missingChunk = '/mod-web/frontend/assets/dev-preview-missing.js';
      await import(/* @vite-ignore */ missingChunk);
      throw new Error('The missing-chunk preview unexpectedly loaded.');
    }
    const statusPage = document.getElementById(STATUS_DOCUMENT_ID) !== null;
    const { default: Page } = preview
      ? await import('./DevFailure.svelte')
      : await pageLoaders[
          statusPage ? 'status' : resolvePage(window.location.pathname, window.location.search)
        ]();
    target.replaceChildren();
    application = mount(Application, {
      target,
      props: { content: { kind: 'page', page: Page }, boot, onfatal },
    });
    await tick();
    if (!fatal && boot.ready()) {
      if (!statusPage) clearRecoveryAttempt();
    } else await unmount(application);
  } catch (cause) {
    const details = boot?.fail(cause);
    console.error('The web interface could not start.', cause);
    const target = document.getElementById('app');
    if (boot && target && details !== undefined) {
      try {
        if (application) await unmount(application);
        application = undefined;
        target.replaceChildren();
        fatal = false;
        application = mount(Application, {
          target,
          props: { content: { kind: 'failure', details }, boot, onfatal },
        });
        await tick();
        if (fatal || !boot.ready()) await unmount(application);
      } catch (fallbackError) {
        boot.fail(fallbackError);
        console.error('The frontend recovery view could not render.', fallbackError);
      }
    }
  }
}

void start();
