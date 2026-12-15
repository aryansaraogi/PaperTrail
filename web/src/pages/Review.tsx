import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { PageSnippet, SourceViewer } from '../components/SourceViewer';
import {
  Button,
  EmptyState,
  ErrorState,
  inputClass,
  PageHeader,
  Pill,
  Skeleton,
} from '../components/ui';
import { api, type QueueItem, type ReviewItem } from '../lib/api';
import { formatCell, label, REASON } from '../lib/format';
import { useToast } from '../lib/toasts';

type Action =
  { kind: 'approve' } | { kind: 'reject' } | { kind: 'correct'; value: string; column?: string };

const DOC_TYPES = ['invoice', 'receipt', 'purchase_order', 'contract'];

/** What each decision does, in words that fit the item. */
function actionLabels(item: QueueItem): { approve: string; reject: string | null } {
  if (item.reason === 'possible_duplicate')
    return item.row_id
      ? { approve: 'Keep both', reject: 'Discard this one' }
      : { approve: 'OK, skip it', reject: null };
  if (item.reason === 'unknown_doc_type') return { approve: 'Leave it out', reject: null };
  if (!item.column_name) return { approve: 'Accept as it is', reject: null };
  return { approve: 'Approve', reject: item.clearable ? 'Clear value' : null };
}

export function Review() {
  const queryClient = useQueryClient();
  const notify = useToast();
  const [position, setPosition] = useState(0);
  const [editing, setEditing] = useState(false);
  const [viewing, setViewing] = useState<QueueItem | null>(null);
  const queue = useQuery({
    queryKey: ['review', 'open'],
    queryFn: () => api<{ total: number; items: QueueItem[] }>('/review?status=open'),
  });
  const items = useMemo(() => queue.data?.items ?? [], [queue.data]);
  const current = Math.min(position, Math.max(0, items.length - 1));

  const resolve = useMutation({
    mutationFn: ({ item, action }: { item: QueueItem; action: Action }) =>
      api<ReviewItem>(`/review/${item.id}/${action.kind}`, {
        method: 'POST',
        ...(action.kind === 'correct' && { json: { value: action.value, column: action.column } }),
      }),
    onSuccess: (updated) => {
      setEditing(false);
      if (updated.status === 'open')
        notify(`Saved, but the check still fails: ${updated.details.message}`, 'warn');
      for (const key of ['review', 'documents', 'document', 'tables', 'table', 'record'])
        queryClient.invalidateQueries({ queryKey: [key] });
    },
    onError: (error) => notify(error.message, 'bad'),
  });
  const { mutate, isPending } = resolve;

  const move = useCallback(
    (step: number) => {
      setEditing(false);
      setPosition(Math.max(0, Math.min(items.length - 1, current + step)));
    },
    [current, items.length],
  );

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      const typing = (event.target as HTMLElement).closest('input, select, textarea');
      const item = items[current];
      if (typing || event.ctrlKey || event.metaKey || event.altKey || !item) return;
      if (event.key === 'Escape') setViewing(null);
      else if (viewing) return;
      else if (event.key === 'v') setViewing(item);
      else if (event.key === 'j') move(1);
      else if (event.key === 'k') move(-1);
      else if (isPending) return;
      else if (event.key === 'a') mutate({ item, action: { kind: 'approve' } });
      else if (event.key === 'r' && actionLabels(item).reject)
        mutate({ item, action: { kind: 'reject' } });
      else if (event.key === 'c' && (item.column_name || item.reason === 'unknown_doc_type')) {
        // Otherwise the "c" ends up in the field that opens.
        event.preventDefault();
        setEditing(true);
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [items, current, isPending, move, mutate, viewing]);

  return (
    <div className="mx-auto max-w-3xl">
      <PageHeader
        title="Review"
        description="Values that need a person to check them."
        actions={
          items.length > 0 && (
            <p className="hidden text-muted sm:block">
              <Key>v</Key> view <Key>a</Key> approve <Key>c</Key> correct <Key>r</Key> reject{' '}
              <Key>j</Key>
              <Key>k</Key> move
            </p>
          )
        }
      />
      {queue.isPending && <Skeleton className="h-72" />}
      {queue.isError && <ErrorState error={queue.error} onRetry={queue.refetch} />}
      {queue.data && items.length === 0 && (
        <EmptyState title="Nothing to review">
          Doubtful values, failed checks and possible duplicates show up here.
        </EmptyState>
      )}
      <ul className="space-y-4">
        {items.map((item, index) => (
          <ReviewCard
            key={item.id}
            item={item}
            active={index === current}
            editing={index === current && editing}
            busy={isPending}
            onFocus={() => {
              if (index !== current) {
                setPosition(index);
                setEditing(false);
              }
            }}
            onEdit={setEditing}
            onAction={(action) => mutate({ item, action })}
            onView={() => setViewing(item)}
          />
        ))}
      </ul>
      {viewing && <DocumentView item={viewing} onClose={() => setViewing(null)} />}
      {queue.data && queue.data.total > items.length && (
        <p className="mt-4 text-center text-muted">
          {queue.data.total - items.length} more follow once these are done.
        </p>
      )}
    </div>
  );
}

/** The whole document, opened at the item's page with its value highlighted. */
function DocumentView({ item, onClose }: { item: QueueItem; onClose: () => void }) {
  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label={`${item.filename}, full document`}
      className="fixed inset-0 z-40 flex justify-end bg-black/40"
      onClick={onClose}
    >
      <div
        className="flex h-full w-full max-w-4xl flex-col border-l border-line bg-panel shadow-xl"
        onClick={(event) => event.stopPropagation()}
      >
        <div className="flex items-center justify-between gap-2 border-b border-line px-4 py-2">
          <h2 className="truncate font-semibold">{item.filename}</h2>
          <div className="flex shrink-0 gap-1">
            <a
              href={`/api/documents/${item.document_id}/file`}
              target="_blank"
              rel="noreferrer"
              className="rounded-md px-3 py-1.5 font-medium text-muted hover:bg-sunken hover:text-ink"
            >
              Open in new tab
            </a>
            <Button variant="ghost" onClick={onClose}>
              Close
            </Button>
          </div>
        </div>
        <div className="min-h-0 flex-1">
          <SourceViewer
            target={{
              document_id: item.document_id,
              mime_type: item.mime_type,
              ...item.location,
            }}
          />
        </div>
      </div>
    </div>
  );
}

function Key({ children }: { children: string }) {
  return (
    <kbd className="ml-2 rounded border border-line bg-panel px-1.5 py-0.5 font-mono text-xs">
      {children}
    </kbd>
  );
}

function ReviewCard({
  item,
  active,
  editing,
  busy,
  onFocus,
  onEdit,
  onAction,
  onView,
}: {
  item: QueueItem;
  active: boolean;
  editing: boolean;
  busy: boolean;
  onFocus: () => void;
  onEdit: (editing: boolean) => void;
  onAction: (action: Action) => void;
  onView: () => void;
}) {
  const ref = useRef<HTMLLIElement>(null);
  const stored = item.current_value ?? item.proposed_value;
  // The agent may propose a value that differs from the stored one.
  const suggestion =
    item.proposed_value && item.column_name && String(item.current_value) !== item.proposed_value
      ? item.proposed_value
      : null;
  const [value, setValue] = useState('');
  const [column, setColumn] = useState(item.column_name ?? '');
  useEffect(() => {
    if (active) ref.current?.scrollIntoView({ block: 'nearest' });
  }, [active]);
  useEffect(() => {
    if (!editing) return;
    setColumn(item.column_name ?? '');
    setValue(String(suggestion ?? stored ?? ''));
  }, [editing, suggestion, stored, item.column_name]);

  const labels = actionLabels(item);
  const chooseType = item.reason === 'unknown_doc_type';
  return (
    <li
      ref={ref}
      onClickCapture={onFocus}
      aria-current={active}
      className={`rounded-lg border bg-panel p-4 ${active ? 'border-accent ring-1 ring-accent' : 'border-line'}`}
    >
      <div className="flex flex-wrap items-center gap-2">
        <Pill tone="warn">{REASON[item.reason] ?? item.reason}</Pill>
        {item.details.confidence !== undefined && !chooseType && (
          <span className="text-xs text-muted">
            {Math.round(item.details.confidence * 100)}% confident
          </span>
        )}
        <Link
          to={`/?document=${item.document_id}`}
          className="ml-auto truncate text-muted hover:underline"
        >
          {item.filename}
        </Link>
      </div>

      {item.column_name && (
        <p className="mt-3">
          <span className="text-muted">{label(item.column_name)}</span>{' '}
          <span className="text-base font-semibold">{formatCell(stored, item.column_name)}</span>
          {suggestion && item.current_value !== null && (
            <span className="text-muted">
              {' '}
              Suggested: <strong className="text-ink">{formatCell(suggestion)}</strong>
            </span>
          )}
        </p>
      )}
      <p className="mt-2">{item.details.message}</p>
      {item.details.explanation && (
        <p className="mt-2 border-l-2 border-line pl-3 text-muted">{item.details.explanation}</p>
      )}
      {item.details.notes && <p className="mt-2 text-muted">{item.details.notes}</p>}
      {item.location && (
        <div className="mt-3">
          <PageSnippet documentId={item.document_id} location={item.location} />
        </div>
      )}

      <div className="mt-4 flex flex-wrap items-center gap-2">
        {editing ? (
          <form
            className="flex flex-1 gap-2"
            onSubmit={(event) => {
              event.preventDefault();
              if (value.trim()) onAction({ kind: 'correct', value, column: column || undefined });
            }}
          >
            {chooseType ? (
              <select
                autoFocus
                aria-label="Document type"
                value={DOC_TYPES.includes(value) ? value : ''}
                onChange={(event) => setValue(event.target.value)}
                className={inputClass}
              >
                <option value="" disabled>
                  Choose a type
                </option>
                {DOC_TYPES.map((type) => (
                  <option key={type} value={type}>
                    {label(type)}
                  </option>
                ))}
              </select>
            ) : (
              <>
                {item.fields.length > 1 && (
                  <select
                    aria-label="Value to correct"
                    value={column}
                    onChange={(event) => {
                      setColumn(event.target.value);
                      const field = item.fields.find((f) => f.column === event.target.value);
                      setValue(String(field?.value ?? ''));
                    }}
                    className={inputClass}
                  >
                    {item.fields.map((field) => (
                      <option key={field.column} value={field.column}>
                        {label(field.column)}
                      </option>
                    ))}
                  </select>
                )}
                <input
                  autoFocus
                  aria-label={label(column || 'value')}
                  value={value}
                  onChange={(event) => setValue(event.target.value)}
                  onKeyDown={(event) => event.key === 'Escape' && onEdit(false)}
                  className={`min-w-0 flex-1 ${inputClass}`}
                />
              </>
            )}
            <Button
              type="submit"
              variant="primary"
              disabled={busy || (chooseType && !DOC_TYPES.includes(value))}
            >
              {chooseType ? 'Process as this type' : 'Save'}
            </Button>
            <Button onClick={() => onEdit(false)}>Cancel</Button>
          </form>
        ) : (
          <>
            {chooseType && (
              <Button variant="primary" disabled={busy} onClick={() => onEdit(true)}>
                Choose type
              </Button>
            )}
            <Button
              variant={chooseType ? 'secondary' : 'primary'}
              disabled={busy}
              onClick={() => onAction({ kind: 'approve' })}
            >
              {labels.approve}
            </Button>
            <Button onClick={onView}>View</Button>
            {item.column_name && (
              <Button disabled={busy} onClick={() => onEdit(true)}>
                Correct
              </Button>
            )}
            {labels.reject && (
              <Button variant="danger" disabled={busy} onClick={() => onAction({ kind: 'reject' })}>
                {labels.reject}
              </Button>
            )}
          </>
        )}
      </div>
    </li>
  );
}
