import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useRef, useState, type DragEvent } from 'react';
import { useSearchParams } from 'react-router-dom';
import { DocumentDrawer } from '../components/DocumentDrawer';
import {
  Button,
  EmptyState,
  ErrorState,
  PageHeader,
  Select,
  Skeleton,
  StatusPill,
} from '../components/ui';
import { api, query, type DocumentListItem } from '../lib/api';
import { formatCost, formatDuration, formatTime, label, STATUS } from '../lib/format';
import { useToast } from '../lib/toasts';

interface UploadResult {
  filename: string;
  document_id: number | null;
  created: boolean;
  error: string | null;
}

const PAGE_SIZE = 50;

export function Inbox() {
  const [params, setParams] = useSearchParams();
  const [status, setStatus] = useState('');
  const [type, setType] = useState('');
  const [page, setPage] = useState(1);
  const selected = Number(params.get('document')) || null;
  const documents = useQuery({
    queryKey: ['documents', { status, type, page }],
    queryFn: () =>
      api<{ items: DocumentListItem[]; total: number }>(
        `/documents${query({ status, type, page, page_size: PAGE_SIZE })}`,
      ),
    placeholderData: keepPreviousData,
  });
  const filtered = status !== '' || type !== '';

  return (
    <>
      <PageHeader
        title="Inbox"
        description="Drop in invoices, receipts, purchase orders or contracts."
      />
      <DropZone />
      <div className="mt-8 mb-3 flex flex-wrap items-center gap-2">
        <h2 className="mr-auto font-semibold">Documents</h2>
        <Select
          label="Status"
          value={status}
          onChange={(value) => {
            setStatus(value);
            setPage(1);
          }}
        >
          <option value="">Any status</option>
          {Object.entries(STATUS).map(([value, { text }]) => (
            <option key={value} value={value}>
              {text}
            </option>
          ))}
        </Select>
        <Select
          label="Type"
          value={type}
          onChange={(value) => {
            setType(value);
            setPage(1);
          }}
        >
          <option value="">Any type</option>
          {['invoice', 'receipt', 'purchase_order', 'contract', 'unknown'].map((value) => (
            <option key={value} value={value}>
              {label(value)}
            </option>
          ))}
        </Select>
      </div>

      {documents.isPending && <Skeleton className="h-64" />}
      {documents.isError && <ErrorState error={documents.error} onRetry={documents.refetch} />}
      {documents.data?.items.length === 0 &&
        (filtered ? (
          <EmptyState title="No documents match these filters" />
        ) : (
          <EmptyState title="No documents yet">
            Drop files above, or copy them into the inbox folder next to the app.
          </EmptyState>
        ))}
      {!!documents.data?.items.length && (
        <div className="overflow-x-auto rounded-lg border border-line bg-panel">
          <table className="w-full text-left">
            <thead className="border-b border-line text-xs text-muted">
              <tr>
                <th className="px-4 py-2.5 font-medium">File</th>
                <th className="px-4 py-2.5 font-medium">Status</th>
                <th className="px-4 py-2.5 font-medium">Type</th>
                <th className="px-4 py-2.5 font-medium">Added</th>
                <th className="px-4 py-2.5 text-right font-medium">Agent time</th>
                <th
                  className="px-4 py-2.5 text-right font-medium"
                  title="What the agents' work would cost at Anthropic API prices. On a Claude subscription you are not billed this; it counts against your plan's usage limit."
                >
                  Est. API cost
                </th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {documents.data.items.map((document) => (
                <tr
                  key={document.id}
                  className={`hover:bg-sunken ${document.id === selected ? 'bg-sunken' : ''}`}
                >
                  <td className="max-w-80 px-4 py-2.5">
                    <button
                      type="button"
                      className="block w-full truncate text-left font-medium hover:underline"
                      onClick={() => setParams({ document: String(document.id) })}
                    >
                      {document.filename}
                    </button>
                  </td>
                  <td className="px-4 py-2.5">
                    <StatusPill status={document.status} />
                    {document.open_reviews > 0 && (
                      <span className="ml-2 text-xs text-muted">{document.open_reviews} open</span>
                    )}
                  </td>
                  <td className="px-4 py-2.5">
                    {document.doc_type ? label(document.doc_type) : '—'}
                  </td>
                  <td className="px-4 py-2.5 whitespace-nowrap text-muted">
                    {formatTime(document.created_at)}
                  </td>
                  <td className="px-4 py-2.5 text-right whitespace-nowrap tabular-nums">
                    {formatDuration(document.duration_ms)}
                  </td>
                  <td className="px-4 py-2.5 text-right tabular-nums">
                    {formatCost(document.cost_usd)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <Pager page={page} pageSize={PAGE_SIZE} total={documents.data?.total ?? 0} onPage={setPage} />
      {selected && <DocumentDrawer id={selected} onClose={() => setParams({})} />}
    </>
  );
}

export function Pager({
  page,
  pageSize,
  total,
  onPage,
}: {
  page: number;
  pageSize: number;
  total: number;
  onPage: (page: number) => void;
}) {
  if (total <= pageSize) return null;
  const last = Math.ceil(total / pageSize);
  return (
    <div className="mt-3 flex items-center justify-end gap-2 text-muted tabular-nums">
      {(page - 1) * pageSize + 1}–{Math.min(page * pageSize, total)} of {total}
      <Button disabled={page <= 1} onClick={() => onPage(page - 1)}>
        Previous
      </Button>
      <Button disabled={page >= last} onClick={() => onPage(page + 1)}>
        Next
      </Button>
    </div>
  );
}

function DropZone() {
  const input = useRef<HTMLInputElement>(null);
  const [over, setOver] = useState(false);
  const queryClient = useQueryClient();
  const notify = useToast();
  const upload = useMutation({
    mutationFn: (files: File[]) => {
      const body = new FormData();
      files.forEach((file) => body.append('files', file));
      return api<UploadResult[]>('/documents', { method: 'POST', body });
    },
    onSuccess: (results) => {
      const added = results.filter((result) => result.created).length;
      if (added) notify(added === 1 ? '1 file added' : `${added} files added`, 'ok');
      for (const result of results) {
        if (result.error) notify(`${result.filename}: ${result.error}`, 'bad');
        else if (!result.created) notify(`${result.filename} was already added before`);
      }
      queryClient.invalidateQueries({ queryKey: ['documents'] });
    },
    onError: (error) => notify(error.message, 'bad'),
  });

  const send = (files: FileList | null) => {
    if (files?.length) upload.mutate([...files]);
  };
  const drop = (event: DragEvent) => {
    event.preventDefault();
    setOver(false);
    send(event.dataTransfer.files);
  };

  return (
    <div
      onDragOver={(event) => {
        event.preventDefault();
        setOver(true);
      }}
      onDragLeave={() => setOver(false)}
      onDrop={drop}
      className={`rounded-lg border-2 border-dashed px-6 py-10 text-center transition-colors ${
        over ? 'border-accent bg-accent-soft' : 'border-line bg-panel'
      }`}
    >
      <p className="font-medium">
        {upload.isPending ? 'Uploading…' : 'Drop PDF, PNG or JPEG files here'}
      </p>
      <p className="mt-1 mb-4 text-muted">Up to 25 MB each. Several at once is fine.</p>
      <Button variant="primary" disabled={upload.isPending} onClick={() => input.current?.click()}>
        Choose files
      </Button>
      <input
        ref={input}
        type="file"
        multiple
        hidden
        accept=".pdf,.png,.jpg,.jpeg"
        onChange={(event) => {
          send(event.target.files);
          // Lets the same file be chosen again.
          event.target.value = '';
        }}
      />
    </div>
  );
}
