import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { api, query, type Issue } from '../lib/api';
import { formatTime } from '../lib/format';
import { useToast } from '../lib/toasts';
import { Button, EmptyState, ErrorState, Pill, Select, Skeleton, type Tone } from './ui';

interface IssueList {
  items: Issue[];
  total: number;
  unresolved: number;
}

const TONE: Record<Issue['severity'], Tone> = { info: 'neutral', warning: 'warn', error: 'bad' };
const COMPONENTS = [
  'worker',
  'runtime',
  'mcp-docs',
  'mcp-db',
  'mcp-reports',
  'api',
  'scheduler',
  'web',
];

export function useUnresolvedCount(): number {
  const { data } = useQuery({
    queryKey: ['issues', 'count'],
    queryFn: () => api<IssueList>('/issues?limit=1'),
  });
  return data?.unresolved ?? 0;
}

function asText(issue: Issue): string {
  return [
    `[${issue.severity}] ${issue.code} (${issue.component}) at ${issue.created_at}`,
    issue.message,
    issue.document_id ? `Document: ${issue.document_id}` : '',
    JSON.stringify(issue.details, null, 2),
  ]
    .filter(Boolean)
    .join('\n');
}

export function IssuePanel({ onClose }: { onClose: () => void }) {
  const [severity, setSeverity] = useState('');
  const [component, setComponent] = useState('');
  const [showResolved, setShowResolved] = useState(false);
  const filters = { severity, component, resolved: showResolved ? undefined : false };
  const issues = useQuery({
    queryKey: ['issues', filters],
    queryFn: () => api<IssueList>(`/issues${query(filters)}`),
  });

  useEffect(() => {
    const close = (event: KeyboardEvent) => event.key === 'Escape' && onClose();
    window.addEventListener('keydown', close);
    return () => window.removeEventListener('keydown', close);
  }, [onClose]);

  return (
    <aside
      aria-label="Issue log"
      className="fixed inset-y-0 right-0 z-40 flex w-full max-w-md flex-col border-l border-line bg-panel shadow-xl"
    >
      <div className="flex items-center justify-between border-b border-line px-4 py-3">
        <h2 className="text-base font-semibold">Issue log</h2>
        <Button variant="ghost" onClick={onClose}>
          Close
        </Button>
      </div>
      <div className="flex flex-wrap items-center gap-2 border-b border-line px-4 py-3">
        <Select label="Severity" value={severity} onChange={setSeverity}>
          <option value="">Any severity</option>
          <option value="error">Errors</option>
          <option value="warning">Warnings</option>
          <option value="info">Info</option>
        </Select>
        <Select label="Component" value={component} onChange={setComponent}>
          <option value="">Any component</option>
          {COMPONENTS.map((name) => (
            <option key={name}>{name}</option>
          ))}
        </Select>
        <label className="flex items-center gap-1.5 text-muted">
          <input
            type="checkbox"
            checked={showResolved}
            onChange={(event) => setShowResolved(event.target.checked)}
          />
          Resolved too
        </label>
        <a
          href={`/api/issues/export${query(filters)}`}
          className="ml-auto font-medium text-accent hover:underline"
        >
          Export CSV
        </a>
      </div>
      <div className="flex-1 space-y-2 overflow-y-auto p-4">
        {issues.isPending && <Skeleton className="h-40" />}
        {issues.isError && <ErrorState error={issues.error} onRetry={issues.refetch} />}
        {issues.data?.items.length === 0 && (
          <EmptyState title="No issues here">Anything that goes wrong is listed here.</EmptyState>
        )}
        {issues.data?.items.map((issue) => (
          <IssueCard key={issue.id} issue={issue} />
        ))}
        {issues.data && issues.data.total > issues.data.items.length && (
          <p className="py-2 text-center text-muted">
            Showing the newest {issues.data.items.length} of {issues.data.total}. The CSV has all of
            them.
          </p>
        )}
      </div>
    </aside>
  );
}

function IssueCard({ issue }: { issue: Issue }) {
  const queryClient = useQueryClient();
  const notify = useToast();
  const resolve = useMutation({
    mutationFn: () =>
      api(`/issues/${issue.id}`, { method: 'PATCH', json: { resolved: !issue.resolved } }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['issues'] }),
    onError: (error) => notify(error.message, 'bad'),
  });
  const copy = () =>
    navigator.clipboard.writeText(asText(issue)).then(
      () => notify('Copied'),
      () => notify('The browser did not allow copying', 'bad'),
    );

  return (
    <article className={`rounded-md border border-line p-3 ${issue.resolved ? 'opacity-60' : ''}`}>
      <div className="flex items-center gap-2 text-xs text-muted">
        <Pill tone={TONE[issue.severity]}>{issue.severity}</Pill>
        <span>{issue.component}</span>
        <span className="ml-auto">{formatTime(issue.created_at)}</span>
      </div>
      <p className="mt-2 break-words">{issue.message}</p>
      <details className="mt-2">
        <summary className="cursor-pointer text-xs text-muted">
          {issue.code}
          {issue.document_id && ` · document ${issue.document_id}`}
        </summary>
        <pre className="mt-2 max-h-64 overflow-auto rounded bg-sunken p-2 font-mono text-xs whitespace-pre-wrap">
          {JSON.stringify(issue.details, null, 2).replaceAll('\\n', '\n')}
        </pre>
      </details>
      <div className="mt-2 flex gap-1">
        <Button variant="ghost" onClick={() => resolve.mutate()} disabled={resolve.isPending}>
          {issue.resolved ? 'Reopen' : 'Mark resolved'}
        </Button>
        <Button variant="ghost" onClick={copy}>
          Copy as text
        </Button>
      </div>
    </article>
  );
}
