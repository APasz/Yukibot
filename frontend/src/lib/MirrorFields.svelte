<script lang="ts">
  import type { MirrorDraft } from './mirrors';
  let { draft = $bindable(), disabled = false }: { draft: MirrorDraft; disabled?: boolean } =
    $props();
  const rootId = $props.id();
  const helpId = `${rootId}-help`;
</script>

<div class="field-grid">
  <label class="field-cell"
    ><span class="field-label">Mirror ID</span><input
      required
      bind:value={draft.project_id}
      {disabled}
      autocomplete="off"
      placeholder="my-program"
    /></label
  >
  <label class="field-cell"
    ><span class="field-label">Display name</span><input
      required
      bind:value={draft.display_name}
      {disabled}
      autocomplete="off"
    /></label
  >
  <div class="field-cell field-cell-wide">
    <label class="field-label" for={rootId}>Publish root (optional)</label><input
      id={rootId}
      bind:value={draft.publish_root}
      {disabled}
      aria-describedby={helpId}
      placeholder="release"
      autocomplete="off"
    />
    <span class="field-note" id={helpId}>
      Folder inside the repository or ZIP. Leave blank for all files.
    </span>
  </div>
</div>
