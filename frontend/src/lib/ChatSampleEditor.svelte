<script lang="ts">
  import {
    authors,
    changePreset,
    references,
    samples,
    severities,
    sources,
    targets,
    type Entry,
    type Reference,
  } from './chat-preview';

  let {
    entry = $bindable(),
    first,
    startTime = $bindable(),
  }: {
    entry: Entry;
    first: boolean;
    startTime: string;
  } = $props();

  const sample = $derived(entry.sample);

  function setReference(kind: Reference) {
    sample.reference =
      kind === 'none'
        ? null
        : {
            author: 'Taylor',
            content: 'Can you check this?',
            ...sample.reference,
            kind,
          };
  }
</script>

{#snippet options(choices: Readonly<Record<string, string>>)}
  {#each Object.entries(choices) as [value, label]}<option {value}>{label}</option>{/each}
{/snippet}

<div class="fields">
  <label
    >Event
    <select bind:value={() => entry.preset, (preset) => changePreset(entry, preset)}>
      {#each Object.keys(samples) as name}<option>{name}</option>{/each}
    </select>
  </label>
  {#if first}
    <label>Start time<input type="time" step="1" bind:value={startTime} /></label>
  {:else}
    <label>Gap in seconds<input type="number" min="0" step="1" bind:value={entry.delay} /></label>
  {/if}
  {#if sample.body.kind === 'text'}
    <label class="wide"
      >Message<textarea rows="3" bind:value={sample.body.content}></textarea></label
    >
  {:else if sample.body.kind === 'embed'}
    <label class="wide">Embed title<input bind:value={sample.body.title} /></label>
    <label class="wide"
      >Description<textarea rows="3" bind:value={sample.body.description}></textarea></label
    >
  {:else if sample.body.kind === 'progress'}
    <label>Badge<input bind:value={sample.body.label} /></label>
    <label>Title<input bind:value={sample.body.title} /></label>
  {:else if sample.body.kind === 'death'}
    <label class="wide">Death details<input bind:value={sample.body.detail} /></label>
  {:else if sample.body.kind === 'event'}
    <label>Badge<input bind:value={sample.body.label} /></label>
    <label
      >Severity<select bind:value={sample.body.severity}>
        {@render options(severities)}
      </select></label
    >
    <label class="wide">Details<input bind:value={sample.body.detail} /></label>
  {:else if sample.body.kind === 'maintenance'}
    {#if sample.body.stage === 'warning'}
      <label class="wide"
        >Minutes until restart<input
          type="number"
          min="0"
          bind:value={sample.body.minutes}
        /></label
      >
    {:else}
      <label
        >Target<select bind:value={sample.body.target}>
          {@render options(targets)}
        </select></label
      >
      <label>Scheduled time<input bind:value={sample.body.scheduled_time} /></label>
    {/if}
  {:else if sample.body.kind === 'app' || sample.body.kind === 'bot'}
    {#if sample.body.kind === 'bot' && sample.body.stage === 'started'}
      <label class="check-label wide"
        ><input type="checkbox" bind:checked={sample.body.debug} />Debug mode</label
      >
    {:else if (sample.body.kind === 'app' && sample.body.state === 'stopped') || (sample.body.kind === 'bot' && sample.body.stage === 'stopping')}
      <label class="wide"
        >Uptime in seconds<input type="number" min="0" bind:value={sample.body.uptime} /></label
      >
    {:else if sample.body.kind === 'bot' || sample.body.state !== 'started'}
      <label class="wide">Summary<input bind:value={sample.body.summary} /></label>
    {/if}
  {/if}
  {#if 'with_embed' in sample.body}
    <label class="check-label wide">
      <input type="checkbox" bind:checked={sample.body.with_embed} />Include relay embed
    </label>
  {/if}
  <label>App name<input bind:value={sample.app_name} /></label>
  {#if sample.source === 'app' || sample.body.kind === 'embed' || ('with_embed' in sample.body && sample.body.with_embed)}
    <label>App colour<input type="color" bind:value={sample.app_color} /></label>
  {/if}
  <label>Source<select bind:value={sample.source}>{@render options(sources)}</select></label>
  <label
    >Author type<select bind:value={sample.author_kind}>{@render options(authors)}</select></label
  >
  {#if sample.source === 'discord_channel'}
    <label class="wide"
      >Channel name<input bind:value={sample.source_label} placeholder="Discord" /></label
    >
  {/if}
  <label>Author<input bind:value={sample.author} /></label>
  <label>Author colour<input bind:value={sample.author_color} placeholder="Default" /></label>
</div>
<details>
  <summary>Reference and media</summary>
  <div class="fields">
    <label class="wide"
      >Reference<select bind:value={() => sample.reference?.kind ?? 'none', setReference}>
        {@render options(references)}
      </select></label
    >
    {#if sample.reference}
      <label>Original author<input bind:value={sample.reference.author} /></label>
      <label>Original message<input bind:value={sample.reference.content} /></label>
    {/if}
    <label class="wide">Avatar URL<input type="url" bind:value={sample.avatar} /></label>
    <label>Link URL<input type="url" bind:value={sample.link_url} /></label>
    {#if sample.link_url}<label>Link label<input bind:value={sample.link_label} /></label>{/if}
    <label>Attachment URL<input type="url" bind:value={sample.attachment_url} /></label>
    {#if sample.attachment_url}<label>Filename<input bind:value={sample.attachment_name} /></label
      >{/if}
  </div>
</details>

<style>
  .fields {
    display: grid;
    gap: 0.75rem;
    grid-template-columns: repeat(auto-fit, minmax(min(100%, 10rem), 1fr));
    padding: 1rem;
  }
  .fields label:not(.check-label) {
    display: grid;
    gap: 0.4rem;
    min-width: 0;
    font-size: 0.8rem;
    color: var(--mod-muted);
  }
  .wide {
    grid-column: 1 / -1;
  }
  textarea {
    resize: vertical;
  }
  details {
    padding: 0;
  }
  summary {
    padding: 1rem;
  }
  details .fields {
    padding-top: 0;
  }
</style>
