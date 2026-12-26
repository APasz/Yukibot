import { truncateMessage, type MessageInput } from '../../notifications/contracts';
import type { NotificationCenter } from '../../notifications';
import type { InstancePath } from '../api';
import { quantity } from '../files';
import { inProgress, launcher, type Job, type Preview } from './metadata';

function providerIssues(issues: Preview['provider_errors']) {
  return issues
    .map(({ provider, message }) => `${launcher(provider).label} · ${message}`)
    .join('\n');
}

export function jobOutcome(job: Job): MessageInput {
  const action = job.kind === 'apply' ? 'Metadata update' : 'Metadata scan';
  if (job.state === 'failed' || job.state === 'cancelled') {
    return {
      tone: job.state === 'failed' ? 'negative' : 'info',
      message: `${action} ${job.state}.${job.kind === 'apply' ? ' No changes were saved.' : ''}`,
      details: job.detail ? truncateMessage(job.detail) : null,
    };
  }
  const result = job.result;
  if (!result) throw new Error('Expected a completed metadata job.');
  if ('ids' in result) {
    return {
      tone: 'positive',
      message: `Updated ${quantity(result.ids.length, 'mod')} · ${quantity(result.type_ids.length, 'type change')}`,
    };
  }
  const exact = result.entries.reduce((n, entry) => n + Number(entry.status === 'exact'), 0);
  const issues = providerIssues(result.provider_errors);
  const summary = `Metadata scan complete. ${exact} exact · ${result.entries.length - exact} unmatched.`;
  return {
    tone: issues ? 'warning' : 'positive',
    message: issues ? `${summary}\n${issues}` : summary,
  };
}

/** Track the current instance across dialog openings without replaying completed jobs. */
export function metadataNotices(center: NotificationCenter, path: InstancePath) {
  const context = { node: path.node_name, app: path.app_name };
  let tracking: string | undefined;
  function notify(input: MessageInput) {
    return center.notify({ ...input, context, message: truncateMessage(input.message) });
  }
  return {
    notify,
    lookup(preview: Preview) {
      if (preview.provider_errors.length) {
        return notify({
          tone: 'warning',
          message: `Saved data for unavailable providers will be kept.\n${providerIssues(preview.provider_errors)}`,
        });
      }
      if (!preview.preview_id && !preview.pages && !preview.files)
        return notify({ tone: 'info', message: 'No new launcher metadata found.' });
    },
    observe(job: Job | null) {
      if (job && inProgress(job)) {
        tracking = job.job_id;
        return false;
      }
      const finished = job && tracking === job.job_id;
      tracking = undefined;
      if (finished) notify(jobOutcome(job));
      return !!finished;
    },
  };
}

export type MetadataNotices = ReturnType<typeof metadataNotices>;
