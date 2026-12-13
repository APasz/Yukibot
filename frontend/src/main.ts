import { mount } from 'svelte';
import './style.css';

const target = document.getElementById('app');
if (!target) throw new Error('The application root is missing.');
const aliases =
  ['/aliases', '/mod-web/aliases'].includes(window.location.pathname) ||
  new URLSearchParams(window.location.search).get('page') === 'aliases';
const { default: Page } = aliases ? await import('./Aliases.svelte') : await import('./App.svelte');
mount(Page, { target });
