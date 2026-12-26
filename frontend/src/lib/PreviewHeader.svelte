<script lang="ts">
  import Icon from './Icon.svelte';
  import { DEV_PREVIEWS_PATH } from './pages';

  let {
    title,
    description,
    hub = false,
  }: {
    title: string;
    description: string;
    hub?: boolean;
  } = $props();
</script>

<svelte:head><title>{title} · Yukibot</title></svelte:head>
<header class="page-hero">
  <div>
    <h1>{title}</h1>
    <p class="hero-description">{description}</p>
  </div>
  <div class="action-group">
    <a href={hub ? '/mod-web' : DEV_PREVIEWS_PATH}>
      <Icon name="arrow-left" />{hub ? 'Home' : 'Dev Previews'}
    </a>
  </div>
</header>

<style>
  header {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 0.75rem;
  }
  header > div:first-child {
    flex: 1 1 23rem;
    min-width: 0;
    overflow-wrap: anywhere;
  }
</style>
