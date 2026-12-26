<script lang="ts">
  import Icon from '../../Icon.svelte';
  import { bytes } from '../../metrics';
  import type { Schema } from './catalogue';
  import type { FileChoice } from './metadata';

  type Project = Schema['ModPageCandidate'];
  type Release = Schema['LauncherMetadataCandidate'];
  let {
    candidates,
    selected,
    choosePage,
    chooseFile,
  }: {
    candidates: Project[] | Release[];
    selected: string[];
    choosePage: (candidate: Project) => void;
    chooseFile: (choice: FileChoice) => void;
  } = $props();

  const reasons = {
    explicit_file_page: 'File page',
    sha1: 'SHA-1',
    filename_and_size: 'Filename and size',
    filename: 'Filename only',
    file_hash: 'File hash',
    file_fingerprint: 'Fingerprint',
    name: 'Name',
    game_version: 'Game version',
    loader: 'Loader',
  } satisfies Record<Schema['LauncherMetadataMatchReason'] | Schema['ModPageMatchReason'], string>;
</script>

{#each candidates as candidate}
  {@const project = 'page' in candidate}
  {@const url = project ? candidate.page.url : candidate.file_page_url}
  {@const chosen = selected.includes(url)}
  <div class="candidate">
    <div>
      <a href={url} target="_blank" rel="noreferrer">
        {project ? candidate.title : candidate.filename}
        <Icon name="external" />
      </a>
      {#if project}
        {#if candidate.author}
          · {candidate.author}{/if}
        {#if candidate.summary}<p>{candidate.summary}</p>{/if}
      {:else}
        <p>
          {candidate.version} · {candidate.release_channel}{candidate.size
            ? ' · ' + bytes(candidate.size)
            : ''}
        </p>
      {/if}
      {#if candidate.loaders.length || candidate.game_versions.length}
        <p>{[...candidate.loaders, ...candidate.game_versions].join(' · ')}</p>
      {/if}
      <span
        >{project ? candidate.confidence + ' · ' : ''}{candidate.match_reasons
          .map((reason) => reasons[reason])
          .join(' · ')}</span
      >
    </div>
    {#if chosen}
      <strong><Icon name="check" />{project ? 'Page added' : 'Selected'}</strong>
    {:else}
      <button
        type="button"
        onclick={() =>
          project ? choosePage(candidate) : chooseFile({ provider: candidate.provider, url })}
      >
        {project ? 'Use page' : 'Use file'}
      </button>
    {/if}
  </div>
{/each}

<style>
  .candidate {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    align-items: center;
    gap: 10px;
    border-top: 1px solid var(--mod-border);
    padding: 10px 12px;
    font-size: 0.76rem;
    background: var(--mod-card-2);
  }
  a {
    color: var(--mod-text);
    font-weight: 600;
  }
  a:hover {
    text-decoration: underline;
  }
  span {
    display: block;
    color: var(--mod-accent-text);
    margin-top: 3px;
  }
  span::first-letter {
    text-transform: uppercase;
  }
  strong {
    display: flex;
    align-items: center;
    gap: 5px;
    color: var(--mod-positive-text);
  }
  @media (max-width: 480px) {
    .candidate {
      grid-template-columns: minmax(0, 1fr);
      gap: 6px;
    }
  }
</style>
