<script lang="ts">
  import type { MirrorDraft } from './mirrors';
  let { draft = $bindable(), disabled = false }: { draft: MirrorDraft; disabled?: boolean } =
    $props();
  const helpId = $props.id();
</script>

<div class="control-grid">
  <label
    ><span class="field-label">Mirror ID</span><input
      required
      bind:value={draft.project_id}
      {disabled}
      autocomplete="off"
      placeholder="my-program"
    /></label
  >
  <label
    ><span class="field-label">Display name</span><input
      required
      bind:value={draft.display_name}
      {disabled}
      autocomplete="off"
    /></label
  >
</div>
<div>
  <label
    ><span class="field-label">Publish root (optional)</span><input
      bind:value={draft.publish_root}
      {disabled}
      aria-describedby={helpId}
      placeholder="release"
      autocomplete="off"
    /></label
  >
  <p class="field-help muted" id={helpId}>
    Folder inside the repository or ZIP. Leave blank for all files.
  </p>
</div>

<style>
  .field-help {
    margin: 6px 0 0;
    font-size: 0.75rem;
  }
  @media (max-width: 600px) {
    .control-grid {
      grid-template-columns: 1fr;
    }
  }
</style>
