import { mount } from 'svelte';
import { resolvePage } from './lib/pages';
import './style.css';

const target = document.getElementById('app');
if (!target) throw new Error('The application root is missing.');
const pageLoaders = {
  previews: () => import('./NoticePreviews.svelte'),
  'dev-previews': () => import('./DevPreviews.svelte'),
  'error-preview': () => import('./ErrorPreview.svelte'),
  'notification-preview': () => import('./NotificationPreviews.svelte'),
  about: () => import('./About.svelte'),
  aliases: () => import('./Aliases.svelte'),
  installer: () => import('./AppInstaller.svelte'),
  mirrors: () => import('./Mirrors.svelte'),
  network: () => import('./App.svelte'),
  signin: () => import('./Signin.svelte'),
  settings: () => import('./Settings.svelte'),
};
const { default: Page } =
  await pageLoaders[resolvePage(window.location.pathname, window.location.search)]();
mount(Page, { target });
