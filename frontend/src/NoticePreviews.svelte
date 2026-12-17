<script lang="ts">
  import type { Middleware } from 'openapi-fetch';
  import { onDestroy } from 'svelte';
  import About from './About.svelte';
  import Aliases from './Aliases.svelte';
  import Network from './App.svelte';
  import AppInstaller from './AppInstaller.svelte';
  import Mirrors from './Mirrors.svelte';
  import Signin from './Signin.svelte';
  import Icon from './lib/Icon.svelte';
  import PreviewFrame from './lib/PreviewFrame.svelte';
  import { api } from './lib/api';
  import {
      noticeScenarios,
      previewFeedback,
      previewPageLabels,
      previewResponse,
      redirectedSigninPreview,
  } from './lib/notice-previews';
  import { INLINE_PREVIEWS_PATH } from './lib/pages';

  const query = new URLSearchParams(window.location.search);
  const frame = query.get('frame') === '1';
  const [firstScenario] = noticeScenarios;
  if (!firstScenario) throw new Error('No inline notice previews are configured.');
  let scenarioId = $state(query.get('scenario') ?? firstScenario.id);
  let viewport = $state<'desktop' | 'phone'>('desktop');
  let revision = $state(0);
  const selected = $derived(noticeScenarios.find((scenario) => scenario.id === scenarioId));
  const scenarios = $derived(
    noticeScenarios.filter((scenario) => scenario.page === selected?.page),
  );
  const pages = Object.entries(previewPageLabels);

  // Each frame owns its transport and sample state; requests never reach a live service.
  if (frame) {
    const middleware: Middleware = { onRequest: ({ request }) => previewResponse(request) };
    const originalFetch = window.fetch;
    api.use(middleware);
    window.fetch = async (input, init) => previewResponse(new Request(input, init));
    onDestroy(() => {
      api.eject(middleware);
      window.fetch = originalFetch;
    });
  }

  function selectPage(page: string): void {
    const scenario = noticeScenarios.find((scenario) => scenario.page === page);
    if (!scenario) throw new Error(`No notice previews for page: ${page}`);
    scenarioId = scenario.id;
  }

  function preventNavigation(event: MouseEvent | SubmitEvent): void {
    if (!frame) return;
    if (event instanceof SubmitEvent) {
      event.preventDefault();
      return;
    }
    const link = event.target instanceof Element ? event.target.closest('a') : null;
    if (link && !link.getAttribute('href')?.startsWith('#')) event.preventDefault();
  }

  $effect(() => {
    if (frame || !selected) return;
    const url = new URL(window.location.href);
    url.searchParams.set('scenario', selected.id);
    window.history.replaceState(null, '', url);
  });
</script>

<svelte:head><title>Page notice previews · Yukibot</title></svelte:head>
<svelte:document onclickcapture={preventNavigation} onsubmitcapture={preventNavigation} />

{#if !selected}
  <main class="app-shell preview-controls">
    <h1>Unknown notice preview</h1>
    <p class="notice error">No scenario named “{scenarioId}” is configured.</p>
    <a class="text-button" href={INLINE_PREVIEWS_PATH}>View available previews</a>
  </main>
{:else if frame}
  {@const scenario = structuredClone(selected)}
  {#if previewFeedback(scenario) === 'signin'}<Signin
      preview={redirectedSigninPreview(scenario.page)}
    />
  {:else if scenario.page === 'network'}<Network preview={scenario.state} />
  {:else if scenario.page === 'aliases'}<Aliases preview={scenario.state} />
  {:else if scenario.page === 'mirrors'}<Mirrors preview={scenario.state} />
  {:else if scenario.page === 'installer'}<AppInstaller preview={scenario.state} />
  {:else if scenario.page === 'signin'}<Signin preview={scenario.state} />
  {:else if scenario.page === 'about'}<About preview={scenario.state} />{/if}
{:else}
  <main class="preview-page">
    <header class="app-shell preview-controls">
      <a class="text-button" href="/mod-web/dev/previews"><Icon name="arrow-left" />Dev Previews</a>
      <div class="preview-heading">
        <div>
          <h1>Page notice previews</h1>
        </div>
        <span class="badge">{noticeScenarios.length} scenarios</span>
      </div>
      <div class="preview-picker">
        <label
          >Page
          <select value={selected.page} onchange={(event) => selectPage(event.currentTarget.value)}>
            {#each pages as [page, label]}<option value={page}>{label}</option>{/each}
          </select>
        </label>
        <label
          >Scenario
          <select bind:value={scenarioId}>
            {#each scenarios as scenario}<option
                value={scenario.id}
                data-feedback={previewFeedback(scenario)}>{scenario.label}</option
              >{/each}
          </select>
        </label>
        <label
          >Viewport
          <select bind:value={viewport}>
            <option value="desktop">Desktop</option>
            <option value="phone">Phone · 390px</option>
          </select>
        </label>
        <button onclick={() => revision++}><Icon name="refresh" />Reset preview</button>
      </div>
      <p class="muted" role="status">{selected.description}</p>
    </header>
    <div class="preview-body">
      {#key `${selected.id}:${revision}`}
        <PreviewFrame
          title={`${previewPageLabels[selected.page]}: ${selected.label}`}
          src={`${INLINE_PREVIEWS_PATH}?frame=1&scenario=${encodeURIComponent(selected.id)}`}
          phone={viewport === 'phone'}
          stretch
        />
      {/key}
    </div>
  </main>
{/if}

<style>
  .preview-page {
    display: grid;
    gap: 20px;
    padding-block: 20px;
  }
  .preview-controls {
    display: grid;
    gap: 16px;
  }
  .preview-controls > .text-button {
    justify-self: start;
  }
  .preview-heading {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 16px;
  }
  .preview-heading h1 {
    margin-bottom: 8px;
  }
  .preview-picker {
    display: grid;
    grid-template-columns: 1fr 1.5fr 1fr auto;
    align-items: end;
    gap: 12px;
  }
  .preview-body {
    padding-inline: var(--layout-gutter);
  }
  @media (max-width: 760px) {
    .preview-picker {
      grid-template-columns: 1fr 1fr;
    }
    .preview-heading {
      align-items: start;
    }
    .preview-heading > .badge {
      white-space: nowrap;
    }
  }
  @media (max-width: 420px) {
    .preview-picker {
      grid-template-columns: 1fr;
    }
    .preview-heading {
      flex-direction: column;
    }
  }
</style>
