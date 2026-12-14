import { mount } from 'svelte';
import { resolvePage } from './lib/pages';
import './style.css';

const target = document.getElementById('app');
if (!target) throw new Error('The application root is missing.');
const page = resolvePage(window.location.pathname, window.location.search);
const { default: Page } =
  page === 'about'
    ? await import('./About.svelte')
    : page === 'aliases'
      ? await import('./Aliases.svelte')
      : page === 'installer'
        ? await import('./AppInstaller.svelte')
        : await import('./App.svelte');
mount(Page, { target });
