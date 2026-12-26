import type { MessageInput } from '../../notifications';
import { quantity } from '../files';
import type { Schema } from './catalogue';

export type Versions = Schema['FactorioModVersions'];
export type Preview = Schema['FactorioModPreview'];
export type Plan = Preview['plan'];
export type Change = Plan['root'];
type Outcome = Schema['ModOutcome'];
type Progress = Schema['ModProgress'];

const CHECK_NAME_MS = 100;

function checkNumber({ completed, total }: Pick<Progress, 'completed' | 'total'>) {
  return Math.min(completed + 1, total);
}

/** Workers start in request order, but one snapshot can cover several completions. */
export function checkSequence(
  names: readonly string[],
  show: (progress: Progress) => void,
  minimumMs = CHECK_NAME_MS,
) {
  const total = names.length;
  if (!total) throw new Error('Select at least one mod to check.');
  let index = 0;
  let available = 1;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let drained: (() => void) | undefined;

  function next() {
    timer = undefined;
    if (index >= available) {
      drained?.();
      return;
    }
    show({ action: 'check_update', completed: index, total, current_name: names[index]! });
    index++;
    timer = setTimeout(next, minimumMs);
  }

  next();
  return {
    report(progress: Progress) {
      if (drained || progress.action !== 'check_update' || progress.total !== total) return;
      available = Math.max(available, checkNumber(progress));
      if (timer === undefined && index < available) next();
    },
    finish() {
      // A cached batch can finish before the first live snapshot.
      available = total;
      return new Promise<void>((resolve) => {
        drained = resolve;
        if (timer === undefined) next();
      });
    },
    cancel() {
      clearTimeout(timer);
      drained?.();
    },
  };
}

export function checkPosition(progress: Pick<Progress, 'completed' | 'total'>) {
  const total = String(progress.total).padStart(2, '0');
  return String(checkNumber(progress)).padStart(total.length, '0') + '/' + total;
}

export const actions = {
  install: 'Install',
  replace: 'Replace',
  update: 'Update',
  downgrade: 'Downgrade',
  keep: 'Keep',
  skip: 'Skipped',
  blocked: 'Blocked',
} satisfies Record<Change['action'], string>;

export function defaultRelease(versions: Versions) {
  const first = versions.versions[0];
  return first?.action === 'downgrade' ? undefined : first;
}

function changesFiles(change: Change) {
  return (
    change.action === 'install' ||
    change.action === 'update' ||
    change.action === 'downgrade' ||
    change.action === 'replace'
  );
}

export function fileChangeCount(plan: Plan) {
  let count = Number(changesFiles(plan.root));
  for (const group of [plan.additional_roots, plan.dependencies]) {
    for (const change of group) if (changesFiles(change)) count++;
  }
  return count;
}

export function requirementText(id: string, req: Schema['FactorioRequirement']) {
  if (req.kind === 'incompatible') return req.parent + ' cannot run with ' + id;
  const constraint = req.operator ? ' ' + req.operator + ' ' + req.version : '';
  return (
    req.parent + ' requires ' + id + constraint + (req.kind === 'optional' ? ' when enabled' : '')
  );
}

export function skipped(plan: Plan) {
  return plan.dependencies.filter((dep) => dep.action === 'skip').map((dep) => dep.mod_id);
}

export function applyRequest(
  revision: string,
  preview: Preview,
  acceptSkips: boolean,
  acceptConflicts: boolean,
): Schema['FactorioModApply'] | undefined {
  const { preview_id, plan } = preview;
  if (
    !preview_id ||
    plan.blocked ||
    (plan.conflicts.length && !acceptConflicts) ||
    (!acceptSkips && plan.dependencies.some((dep) => dep.action === 'skip'))
  )
    return;
  return {
    revision,
    preview_id,
    acknowledge_skipped: acceptSkips,
    acknowledge_conflicts: acceptConflicts,
  };
}

function checkStatus({ success, update }: Outcome) {
  if (!success || !update) return 'failed';
  if (update.blocked) return 'blocked';
  if (changesFiles(update.root)) return 'update';
  return update.dependencies.some(changesFiles) ? 'dependencies' : 'current';
}

type CheckStatus = ReturnType<typeof checkStatus>;

const labels = {
  failed: { label: 'Check failed', review: null },
  blocked: { label: 'Blocked', review: 'Review' },
  update: { label: 'Update', review: 'Review update' },
  dependencies: { label: 'Dependencies', review: 'Review dependencies' },
  current: { label: 'Current', review: null },
} satisfies Record<CheckStatus, { label: string; review: string | null }>;

// Keep only row data. A review always requests a fresh, single-use preview.
function checkSummary(outcome: Outcome) {
  const status = checkStatus(outcome);
  const { label, review } = labels[status];
  return {
    status,
    review,
    label,
    availableVersion:
      status === 'update'
        ? (outcome.available_version ?? outcome.update?.root.target_version)
        : undefined,
    message:
      status === 'current' && !outcome.update?.warning
        ? outcome.update?.root.reason
        : outcome.message,
    warning: status === 'failed' || status === 'blocked' || !!outcome.update?.warning,
  } as const;
}

export type CheckSummary = ReturnType<typeof checkSummary>;

export type UpdateChecks = {
  revision: string;
  rows: ReadonlyMap<string, CheckSummary>;
  needsReview: number;
};

export function updateChecks(
  revision: string,
  results: readonly Outcome[],
  previous?: UpdateChecks,
) {
  const retained = previous?.revision === revision ? previous : undefined;
  const rows = new Map(retained?.rows);
  let needsReview = retained?.needsReview ?? 0;
  const counts: Record<CheckStatus, number> = {
    update: 0,
    dependencies: 0,
    failed: 0,
    blocked: 0,
    current: 0,
  };
  for (const outcome of results) {
    const before = rows.get(outcome.id);
    const summary = checkSummary(outcome);
    if (before && before.status !== 'current') needsReview--;
    if (summary.status !== 'current') needsReview++;
    counts[summary.status]++;
    rows.set(outcome.id, summary);
  }
  return { checks: { revision, rows, needsReview }, notice: updateNotice(results.length, counts) };
}

function updateNotice(total: number, counts: Record<CheckStatus, number>): MessageInput {
  const { update, dependencies, blocked, failed, current } = counts;
  const parts = [quantity(total, 'mod') + ' checked'];
  if (update) parts.push(quantity(update, 'update'));
  if (dependencies) parts.push(quantity(dependencies, 'dependency change'));
  if (blocked) parts.push(blocked + ' blocked');
  if (failed) parts.push(failed + ' failed');
  if (current) parts.push(current + ' current');
  return { message: parts.join(' · '), tone: blocked || failed ? 'warning' : 'positive' };
}
