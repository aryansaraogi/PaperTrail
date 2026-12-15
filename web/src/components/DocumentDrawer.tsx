import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect } from 'react';
import { Link } from 'react-router-dom';
import { api, type DocumentDetail, type Run } from '../lib/api';
import { formatCost, formatDuration, formatTime, label, REASON } from '../lib/format';
import { useToast } from '../lib/toasts';
import { Button, ErrorState, Pill, Skeleton, StatusPill } from './ui';

const STAGE: Record<Run['stage'], string> = {
  intake: 'Classify',
  extract: 'Extract',
  validate: 'Check problems',
};

export function DocumentDrawer({ id, onClose }: { id: number; onClose: () => void }) {
  const queryClient = useQueryClient();
  const notify = useToast();
  const detail = useQuery({
    queryKey: ['document', id],
    queryFn: () => api<DocumentDetail>(`/documents/${id}`),
  });
  const reprocess = useMutation({
    mutationFn: () => api(`/documents/${id}/reprocess`, { method: 'POST' }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['document', id] }),
    onError: (error) => notify(error.message, 'bad'),
  });
  const remove = useMutation({
    mutationFn: () => api(`/documents/${id}`, { method: 'DELETE' }),
    onSuccess: () => {
      queryClient.invalidateQueries();
      onClose();
    },
    onError: (error) => notify(error.message, 'bad'),
  });

  useEffect(() => {
    const close = (event: KeyboardEvent) => event.key === 'Escape' && onClose();
    window.addEventListener('keydown', close);
    return () => window.removeEventListener('keydown', close);
  }, [onClose]);

  const document = detail.data;
  return (
    <aside
      aria-label="Document details"
      className="fixed inset-y-0 right-0 z-30 flex w-full max-w-lg flex-col border-l border-line bg-panel shadow-xl"
    >
      <div className="flex items-start justify-between gap-3 border-b border-line px-5 py-4">
        <div className="min-w-0">
          <h2 className="truncate text-base font-semibold">{document?.filename ?? 'Document'}</h2>
          {document && (
            <p className="mt-1 flex flex-wrap items-center gap-2 text-muted">
              <StatusPill status={document.status} />
              {document.doc_type && label(document.doc_type)}
              {document.page_count &&
                ` · ${document.page_count} page${document.page_count > 1 ? 's' : ''}`}
            </p>
          )}
        </div>
        <Button variant="ghost" onClick={onClose}>
          Close
        </Button>
      </div>

      <div className="flex-1 space-y-7 overflow-y-auto px-5 py-5">
        {detail.isPending && <Skeleton className="h-64" />}
        {detail.isError && <ErrorState error={detail.error} onRetry={detail.refetch} />}
        {document && (
          <>
            {document.error && (
              <p className="rounded-md bg-bad-soft px-3 py-2 text-bad">{document.error}</p>
            )}
            {document.job?.status === 'retry_wait' && (
              <p className="rounded-md bg-warn-soft px-3 py-2 text-warn">
                Trying again at {formatTime(document.job.run_after)}. Last problem:{' '}
                {document.job.last_error}
              </p>
            )}

            <section>
              <h3 className="mb-2 font-semibold">Steps</h3>
              {document.runs.length === 0 && <p className="text-muted">No agent has run yet.</p>}
              <ol className="space-y-3">
                {document.runs.map((run) => (
                  <li key={run.id} className="flex gap-3">
                    <RunDot status={run.status} />
                    <div className="min-w-0 flex-1">
                      <p className="flex justify-between gap-2">
                        <span className="font-medium">{STAGE[run.stage]}</span>
                        <span className="text-muted tabular-nums">
                          {run.status === 'running'
                            ? 'Running…'
                            : `${formatDuration(run.duration_ms)} · est. ${formatCost(run.cost_usd)}`}
                        </span>
                      </p>
                      <p className="text-xs text-muted">
                        {formatTime(run.started_at)}
                        {run.model && ` · ${run.model}`}
                        {run.status === 'failed' && ' · failed, see the issue log'}
                      </p>
                      {run.notes && <p className="mt-1">{run.notes}</p>}
                    </div>
                  </li>
                ))}
              </ol>
            </section>

            <section>
              <h3 className="mb-2 font-semibold">Extracted records</h3>
              {document.records.length === 0 && <p className="text-muted">Nothing stored.</p>}
              <ul className="space-y-1">
                {document.records.map((record) => (
                  <li key={`${record.table}-${record.row_id}`}>
                    <Link
                      className="font-medium text-accent hover:underline"
                      to={`/data?table=${record.table}&row=${record.row_id}`}
                    >
                      {record.label}
                    </Link>{' '}
                    <span className="text-muted">in {label(record.table).toLowerCase()}</span>
                  </li>
                ))}
              </ul>
            </section>

            {document.review_items.length > 0 && (
              <section>
                <h3 className="mb-2 font-semibold">Review items</h3>
                <ul className="space-y-3">
                  {document.review_items.map((item) => (
                    <li key={item.id}>
                      <div className="flex items-center gap-2">
                        <Pill tone={item.status === 'open' ? 'warn' : 'neutral'}>
                          {item.status === 'open' ? REASON[item.reason] : label(item.status)}
                        </Pill>
                        {item.column_name && <span>{label(item.column_name)}</span>}
                      </div>
                      <p className="mt-1 text-muted">{item.details.message}</p>
                    </li>
                  ))}
                </ul>
                {document.review_items.some((item) => item.status === 'open') && (
                  <Link
                    className="mt-3 inline-block font-medium text-accent hover:underline"
                    to="/review"
                  >
                    Go to review
                  </Link>
                )}
              </section>
            )}
          </>
        )}
      </div>

      {document && (
        <div className="flex gap-2 border-t border-line px-5 py-3">
          <Button
            disabled={reprocess.isPending}
            onClick={() => {
              if (
                document.records.length === 0 ||
                confirm(
                  'Process this file again? Its extracted values and corrections are replaced.',
                )
              )
                reprocess.mutate();
            }}
          >
            Reprocess
          </Button>
          <a
            href={`/api/documents/${id}/file`}
            target="_blank"
            rel="noreferrer"
            className="inline-flex items-center rounded-md border border-line px-3 py-1.5 font-medium hover:bg-sunken"
          >
            Open file
          </a>
          <Button
            variant="danger"
            className="ml-auto"
            disabled={remove.isPending}
            onClick={() => {
              if (confirm('Delete this file and everything extracted from it?')) remove.mutate();
            }}
          >
            Delete
          </Button>
        </div>
      )}
    </aside>
  );
}

function RunDot({ status }: { status: Run['status'] }) {
  const color = { running: 'bg-accent animate-pulse', succeeded: 'bg-ok', failed: 'bg-bad' };
  return <span className={`mt-1.5 size-2.5 shrink-0 rounded-full ${color[status]}`} />;
}
