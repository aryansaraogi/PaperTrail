import { keepPreviousData, useQuery } from '@tanstack/react-query';
import {
  flexRender,
  getCoreRowModel,
  useReactTable,
  type ColumnDef,
  type SortingState,
} from '@tanstack/react-table';
import { useEffect, useMemo, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { SourceViewer } from '../components/SourceViewer';
import {
  Button,
  EmptyState,
  ErrorState,
  inputClass,
  PageHeader,
  Pill,
  Skeleton,
} from '../components/ui';
import {
  api,
  query,
  type RecordDetail,
  type Row,
  type TableInfo,
  type TablePage,
} from '../lib/api';
import { formatCell, label } from '../lib/format';
import { Pager } from './Inbox';

const PAGE_SIZE = 50;

interface Cell {
  row: number;
  column: string;
}

export function Data() {
  const [params, setParams] = useSearchParams();
  const tables = useQuery({ queryKey: ['tables'], queryFn: () => api<TableInfo[]>('/tables') });
  const table = params.get('table') ?? 'invoices';
  const row = Number(params.get('row')) || null;
  const column = params.get('column');
  const cell = row ? { row, column: column ?? '' } : null;

  const select = (next: Cell | null) =>
    setParams(next ? { table, row: String(next.row), column: next.column } : { table });

  return (
    <div className="flex h-full flex-col">
      <PageHeader
        title="Data"
        description="Click a value to see where it stands in the original document."
        actions={
          <a
            href="/api/export/xlsx"
            download
            className="rounded-md border border-line bg-panel px-3 py-1.5 font-medium hover:bg-sunken"
          >
            Export all data to Excel
          </a>
        }
      />
      <div role="tablist" className="mb-4 flex flex-wrap gap-1">
        {tables.data?.map(({ name, row_count }) => (
          <button
            key={name}
            type="button"
            role="tab"
            aria-selected={name === table}
            onClick={() => setParams({ table: name })}
            className={`rounded-md px-3 py-1.5 font-medium ${
              name === table ? 'bg-accent-soft text-accent' : 'text-muted hover:bg-sunken'
            }`}
          >
            {label(name)} <span className="font-normal tabular-nums">{row_count}</span>
          </button>
        ))}
      </div>
      <div className="flex min-h-0 flex-1 flex-col gap-4 xl:flex-row">
        <div className="min-w-0 flex-1 overflow-y-auto">
          <Grid key={table} table={table} selected={cell} onSelect={select} />
        </div>
        {cell && (
          <SourcePanel table={table} cell={cell} onSelect={select} onClose={() => select(null)} />
        )}
      </div>
    </div>
  );
}

function Grid({
  table,
  selected,
  onSelect,
}: {
  table: string;
  selected: Cell | null;
  onSelect: (cell: Cell) => void;
}) {
  const [page, setPage] = useState(1);
  const [sorting, setSorting] = useState<SortingState>([]);
  const [search, setSearch] = useState('');
  const [filter, setFilter] = useState('');
  useEffect(() => {
    const timer = setTimeout(() => {
      setFilter(search);
      setPage(1);
    }, 300);
    return () => clearTimeout(timer);
  }, [search]);

  const sort = sorting[0] && `${sorting[0].desc ? '-' : ''}${sorting[0].id}`;
  const rows = useQuery({
    queryKey: ['table', table, { page, sort, filter }],
    queryFn: () =>
      api<TablePage>(`/tables/${table}${query({ page, page_size: PAGE_SIZE, sort, filter })}`),
    placeholderData: keepPreviousData,
  });

  const columns = useMemo<ColumnDef<Row>[]>(
    () =>
      (rows.data?.columns ?? [])
        .filter(({ name }) => name !== 'id')
        // The source file is the least interesting column, so it goes last.
        .sort((a, b) => Number(a.name === 'document_id') - Number(b.name === 'document_id'))
        .map(({ name, kind }) => ({
          id: name,
          accessorFn: (row) => rows.data?.labels[name]?.[String(row[name])] ?? row[name],
          header: label(name),
          meta: { numeric: kind === 'number' },
          cell: (context) => formatCell(context.getValue(), name),
        })),
    [rows.data?.columns, rows.data?.labels],
  );
  const grid = useReactTable({
    data: rows.data?.rows ?? [],
    columns,
    state: { sorting },
    onSortingChange: (next) => {
      setSorting(next);
      setPage(1);
    },
    getCoreRowModel: getCoreRowModel(),
    getRowId: (row) => String(row.id),
    manualSorting: true,
    manualPagination: true,
  });
  // The source panel narrows the grid, which can push the chosen cell out of sight.
  const scroller = useRef<HTMLDivElement>(null);
  useEffect(() => {
    scroller.current
      ?.querySelector('[aria-current=true]')
      ?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  }, [selected?.row, selected?.column]);
  const isNumeric = (column: { columnDef: { meta?: unknown } }) =>
    (column.columnDef.meta as { numeric: boolean }).numeric;

  return (
    <>
      <input
        type="search"
        value={search}
        onChange={(event) => setSearch(event.target.value)}
        placeholder={`Search ${label(table).toLowerCase()}`}
        aria-label="Search"
        className={`mb-3 w-72 max-w-full ${inputClass}`}
      />
      {rows.isPending && <Skeleton className="h-64" />}
      {rows.isError && <ErrorState error={rows.error} onRetry={rows.refetch} />}
      {rows.data?.rows.length === 0 && (
        <EmptyState title={filter ? 'Nothing matches this search' : 'No records yet'}>
          {!filter && 'They appear here once documents have been processed.'}
        </EmptyState>
      )}
      {!!rows.data?.rows.length && (
        <div ref={scroller} className="overflow-x-auto rounded-lg border border-line bg-panel">
          <table className="w-full text-left">
            <thead className="border-b border-line text-xs text-muted">
              <tr>
                {grid.getFlatHeaders().map((header) => (
                  <th
                    key={header.id}
                    aria-sort={
                      { asc: 'ascending', desc: 'descending', none: 'none' }[
                        header.column.getIsSorted() || 'none'
                      ] as 'ascending' | 'descending' | 'none'
                    }
                    className={`font-medium ${isNumeric(header.column) ? 'text-right' : ''}`}
                  >
                    <button
                      type="button"
                      onClick={header.column.getToggleSortingHandler()}
                      className="px-3 py-2.5 whitespace-nowrap hover:text-ink"
                    >
                      {flexRender(header.column.columnDef.header, header.getContext())}
                      {{ asc: ' ↑', desc: ' ↓' }[header.column.getIsSorted() as string] ?? ''}
                    </button>
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {grid.getRowModel().rows.map((row) => (
                <tr key={row.id} className={row.original.id === selected?.row ? 'bg-sunken' : ''}>
                  {row.getVisibleCells().map((cell) => {
                    const doubtful = row.original._doubtful.includes(cell.column.id);
                    const active =
                      row.original.id === selected?.row && cell.column.id === selected.column;
                    return (
                      <td key={cell.id} className="p-0">
                        <button
                          type="button"
                          aria-current={active || undefined}
                          title={doubtful ? 'The agent was not sure about this value' : undefined}
                          onClick={() => onSelect({ row: row.original.id, column: cell.column.id })}
                          className={`block w-full max-w-72 truncate px-3 py-2 hover:bg-accent-soft ${
                            isNumeric(cell.column) ? 'text-right tabular-nums' : 'text-left'
                          } ${active ? 'bg-accent-soft font-medium' : ''}`}
                        >
                          <span
                            className={doubtful ? 'border-b-2 border-dotted border-amber-500' : ''}
                          >
                            {flexRender(cell.column.columnDef.cell, cell.getContext())}
                          </span>
                        </button>
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <Pager page={page} pageSize={PAGE_SIZE} total={rows.data?.total ?? 0} onPage={setPage} />
    </>
  );
}

function SourcePanel({
  table,
  cell,
  onSelect,
  onClose,
}: {
  table: string;
  cell: Cell;
  onSelect: (cell: Cell) => void;
  onClose: () => void;
}) {
  const record = useQuery({
    queryKey: ['record', table, cell.row],
    queryFn: () => api<RecordDetail>(`/records/${table}/${cell.row}`),
  });
  // A vendor is its own record, so its name is traced through the vendors table.
  const vendorId = cell.column === 'vendor_id' ? record.data?.values.vendor_id : null;
  const vendor = useQuery({
    queryKey: ['record', 'vendors', vendorId],
    queryFn: () => api<RecordDetail>(`/records/vendors/${vendorId}`),
    enabled: !!vendorId,
  });

  const provenance = record.data?.provenance ?? {};
  const anywhere = Object.values(provenance)[0];
  const source = vendorId ? vendor.data?.provenance.name : provenance[cell.column];
  const target = source ?? (anywhere && { ...anywhere, bbox: null, source_quote: null });

  return (
    <section
      aria-label="Source"
      className="flex h-[70vh] flex-col overflow-hidden rounded-lg border border-line bg-panel xl:h-auto xl:w-[46%]"
    >
      <div className="flex items-center justify-between gap-2 border-b border-line px-4 py-2">
        <h2 className="truncate font-semibold">{target?.filename ?? 'Source'}</h2>
        <Button variant="ghost" onClick={onClose}>
          Close
        </Button>
      </div>
      {record.isPending && <Skeleton className="m-4 h-64" />}
      {record.isError && (
        <div className="p-4">
          <ErrorState error={record.error} onRetry={record.refetch} />
        </div>
      )}
      {record.data && !target && (
        <p className="p-6 text-muted">There is no source information for this record.</p>
      )}
      {target && (
        <>
          <div className="min-h-0 flex-1">
            <SourceViewer target={target} />
          </div>
          <div className="border-t border-line px-4 py-3">
            {source ? (
              <>
                <p className="flex flex-wrap items-center gap-2">
                  <span className="text-muted">{label(cell.column)}</span>
                  <span className="font-semibold">
                    {vendorId
                      ? source.value
                      : formatCell(record.data?.values[cell.column], cell.column)}
                  </span>
                  {source.source === 'human' ? (
                    <Pill tone="accent">Entered by a person</Pill>
                  ) : (
                    <Pill tone={source.confidence < 0.85 ? 'warn' : 'ok'}>
                      {Math.round(source.confidence * 100)}% confident
                    </Pill>
                  )}
                  {!source.bbox && <Pill tone="warn">Not found on the page</Pill>}
                </p>
                {source.source_quote && (
                  <p className="mt-1 text-muted">
                    Page {source.page_number}: “{source.source_quote}”
                  </p>
                )}
              </>
            ) : cell.column ? (
              <p className="text-muted">
                {label(cell.column)} was not read from the document, so there is nothing to
                highlight.
              </p>
            ) : (
              <div className="flex flex-wrap gap-1">
                {Object.keys(provenance).map((column) => (
                  <Button key={column} onClick={() => onSelect({ row: cell.row, column })}>
                    {label(column)}
                  </Button>
                ))}
              </div>
            )}
          </div>
        </>
      )}
    </section>
  );
}
