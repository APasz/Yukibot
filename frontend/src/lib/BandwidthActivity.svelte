<script lang="ts" module>
  import type { BandwidthProgress } from './bandwidth';

  const phases = {
    connecting: { label: 'Connecting…', operation: 'link :: establishing connection' },
    idle: { label: 'Measuring idle latency…', operation: 'ping :: sampling round trips' },
    download: { label: 'Downloading…', operation: 'rx :: receiving test data' },
    upload: { label: 'Uploading…', operation: 'tx :: sending test data' },
  } as const satisfies Record<BandwidthProgress['phase'], { label: string; operation: string }>;
  const laneDelays = [0, 0.31, 0.62, 0.93] as const;
  const packetOffsets = [0, 1] as const;
</script>

<script lang="ts">
  import Icon from './Icon.svelte';
  import { dataSize } from './metrics';
  import type { Target } from './types';

  let { target, progress }: { target: Target; progress: BandwidthProgress } = $props();
  const phase = $derived(phases[progress.phase]);
</script>

<section class="bandwidth-activity" data-phase={progress.phase} aria-label="Speed test progress">
  <div class="activity-heading">
    <span role="status">{phase.label} <span class="activity-target">· {target.label}</span></span>
    {#if progress.phase === 'download' || progress.phase === 'upload'}
      <span class="transfer-count"
        >{dataSize(progress.transferred_bytes)}
        {progress.phase === 'download' ? 'received' : 'sent'}</span
      >
    {/if}
  </div>
  <div class="packet-diagram" aria-hidden="true">
    <div class="endpoint"><Icon name="monitor" /><span>Browser</span></div>
    <div class="packet-channel">
      {#each laneDelays as delay, lane}
        <div class="packet-lane">
          {#each packetOffsets as offset}
            <span
              class="packet"
              class:probe={lane === 1 && offset === 0}
              style:animation-delay={`${-(delay + offset)}s`}
            ></span>
          {/each}
        </div>
      {/each}
      {#if progress.phase === 'connecting'}<span class="handshake"></span>{/if}
    </div>
    <div class="endpoint">
      <Icon name="server" /><span data-tooltip={target.label}>{target.label}</span>
    </div>
  </div>
  <div class="terminal-line" aria-hidden="true">
    <span class="prompt">›</span><span>{phase.operation}</span><span class="caret"></span>
  </div>
</section>

<style>
  .bandwidth-activity {
    min-width: 0;
    margin-top: 12px;
    border: 1px solid var(--mod-border);
    background: var(--mod-bg);
  }
  .activity-heading {
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 4px 12px;
    padding: 8px 12px;
    color: var(--mod-accent-text);
    font-size: 0.75rem;
  }
  .activity-target,
  .transfer-count {
    color: var(--mod-muted);
  }
  .transfer-count {
    font-variant-numeric: tabular-nums;
  }
  .packet-diagram {
    display: grid;
    grid-template-columns: minmax(0, 5rem) minmax(0, 1fr) minmax(0, 5rem);
    align-items: center;
    gap: 12px;
    max-width: 48rem;
    margin: 12px auto 20px;
    padding-inline: 12px;
  }
  .endpoint {
    display: grid;
    justify-items: center;
    min-width: 0;
    gap: 6px;
    color: var(--mod-muted);
    font-size: 0.7rem;
  }
  .endpoint :global(.icon) {
    width: 28px;
    height: 28px;
  }
  .endpoint > span {
    max-width: 100%;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .packet-channel,
  .packet-lane {
    position: relative;
    min-width: 0;
  }
  .packet-lane {
    height: 8px;
    overflow: hidden;
  }
  .packet-lane::before {
    content: '';
    position: absolute;
    inset: 3px 0 auto;
    height: 1px;
    background: var(--mod-accent-wash);
  }
  .packet {
    position: absolute;
    inset: 1px 0 auto;
    height: 5px;
    animation: packet-flow 2s linear infinite;
  }
  .packet::after {
    content: '';
    position: absolute;
    inset: 0 0 0 auto;
    width: 10px;
    background: var(--mod-accent);
  }
  [data-phase='upload'] .packet {
    animation-direction: reverse;
  }
  [data-phase='idle'] .packet {
    animation-duration: 3s;
    animation-direction: alternate;
  }
  [data-phase='connecting'] .packet,
  [data-phase='idle'] .packet:not(.probe) {
    display: none;
  }
  .handshake {
    position: absolute;
    top: calc(50% - 3px);
    left: calc(50% - 3px);
    width: 6px;
    height: 6px;
    background: var(--mod-accent);
    animation: handshake 2s ease-in-out infinite;
  }
  .terminal-line {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 8px;
    padding: 8px 12px;
    border-top: 1px solid var(--mod-border);
    color: var(--mod-muted);
    font:
      0.7rem ui-monospace,
      SFMono-Regular,
      Consolas,
      monospace;
  }
  .prompt {
    color: var(--mod-accent-text);
  }
  .caret {
    width: 6px;
    height: 12px;
    background: var(--mod-accent);
    animation: caret 1.4s step-end infinite;
  }
  @keyframes packet-flow {
    from {
      transform: translateX(0);
      opacity: 0;
    }
    12%,
    88% {
      opacity: 1;
    }
    to {
      transform: translateX(calc(-100% + 10px));
      opacity: 0;
    }
  }
  @keyframes handshake {
    0%,
    100% {
      opacity: 0.2;
    }
    50% {
      opacity: 1;
    }
  }
  @keyframes caret {
    0%,
    65% {
      opacity: 1;
    }
    66%,
    100% {
      opacity: 0;
    }
  }
  @media (max-width: 480px) {
    .packet-diagram {
      grid-template-columns: minmax(0, 3.5rem) minmax(0, 1fr) minmax(0, 3.5rem);
      gap: 8px;
    }
  }
  @media (prefers-reduced-motion: reduce) {
    .packet,
    .handshake,
    .caret {
      animation: none;
    }
    .packet:not(.probe),
    .caret {
      display: none;
    }
    .probe {
      transform: translateX(-50%);
    }
  }
</style>
