export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
  }
}

export async function api<T>(
  path: string,
  init: RequestInit & { json?: unknown } = {},
): Promise<T> {
  const { json, ...rest } = init;
  let response: Response;
  try {
    response = await fetch(`/api${path}`, {
      ...rest,
      ...(json !== undefined && {
        method: rest.method ?? 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(json),
      }),
    });
  } catch {
    throw new ApiError('The API is not reachable. Is `make dev` still running?', 0);
  }
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new ApiError(describe(body?.detail, response.status), response.status);
  }
  return response.status === 204 ? (undefined as T) : response.json();
}

function describe(detail: unknown, status: number): string {
  if (typeof detail === 'string') return detail;
  // FastAPI reports invalid input as a list of problems.
  if (Array.isArray(detail) && detail[0]?.msg) return String(detail[0].msg);
  // The Vite proxy answers 500 with an empty body when nothing listens on the API port.
  return status === 500 ? 'The API did not answer properly' : `Request failed (${status})`;
}

export function query(params: Record<string, string | number | boolean | null | undefined>) {
  const entries = Object.entries(params).filter(
    ([, value]) => value !== undefined && value !== null && value !== '',
  );
  return entries.length
    ? `?${new URLSearchParams(entries.map(([k, v]) => [k, String(v)] as [string, string]))}`
    : '';
}

export interface Health {
  ok: boolean;
  db: { ok: boolean; error?: string };
  worker: { ok: boolean; last_seen: string | null };
  claude: { status: string; message: string; version?: string; retry_at?: string };
}

export type DocType = 'invoice' | 'receipt' | 'purchase_order' | 'contract' | 'unknown';
export type DocStatus =
  | 'queued'
  | 'parsing'
  | 'classifying'
  | 'extracting'
  | 'validating'
  | 'stored'
  | 'needs_review'
  | 'failed';

export interface DocumentSummary {
  id: number;
  filename: string;
  mime_type: string;
  page_count: number | null;
  doc_type: DocType | null;
  doc_type_confidence: number | null;
  status: DocStatus;
  source: 'upload' | 'inbox';
  error: string | null;
  created_at: string;
}

export interface DocumentListItem extends DocumentSummary {
  duration_ms: number | null;
  cost_usd: number | null;
  open_reviews: number;
}

export interface Run {
  id: number;
  stage: 'intake' | 'extract' | 'validate';
  status: 'running' | 'succeeded' | 'failed';
  model: string | null;
  started_at: string;
  duration_ms: number | null;
  cost_usd: number | null;
  notes: string | null;
}

export interface ReviewItem {
  id: number;
  document_id: number;
  table_name: string | null;
  row_id: number | null;
  column_name: string | null;
  reason: string;
  details: {
    message?: string;
    explanation?: string;
    likely_source?: 'document' | 'extraction';
    confidence?: number;
    notes?: string;
    closed_by?: string;
  };
  proposed_value: string | null;
  status: 'open' | 'approved' | 'corrected' | 'rejected';
  resolved_value: string | null;
}

export interface DocumentDetail extends DocumentSummary {
  pages: { page_number: number; width: number; height: number; ocr_used: boolean }[];
  runs: Run[];
  records: { table: string; row_id: number; label: string }[];
  review_items: ReviewItem[];
  job: {
    status: string;
    attempts: number;
    max_attempts: number;
    run_after: string;
    last_error: string | null;
  } | null;
}

export interface BBox {
  x0: number;
  y0: number;
  x1: number;
  y1: number;
}

export interface SourceLocation {
  page_number: number | null;
  bbox: BBox | null;
  source_quote: string | null;
  page_width: number | null;
  page_height: number | null;
}

export interface QueueItem extends ReviewItem {
  filename: string;
  mime_type: string;
  current_value: string | number | null;
  clearable: boolean;
  fields: { column: string; value: string | number | null }[];
  location: SourceLocation | null;
}

export interface Provenance extends SourceLocation {
  value: string | null;
  confidence: number;
  source: 'agent' | 'human';
  document_id: number;
  filename: string;
  mime_type: string;
}

export interface RecordDetail {
  table: string;
  row_id: number;
  values: Record<string, unknown>;
  provenance: Record<string, Provenance>;
}

export interface TableInfo {
  name: string;
  description: string;
  row_count: number;
}

export type Row = Record<string, unknown> & { id: number; _doubtful: string[] };

export interface TablePage {
  name: string;
  columns: { name: string; kind: 'id' | 'number' | 'date' | 'text' }[];
  rows: Row[];
  labels: Record<string, Record<string, string>>;
  total: number;
  page: number;
  page_size: number;
}

export interface Issue {
  id: number;
  created_at: string;
  severity: 'info' | 'warning' | 'error';
  component: string;
  code: string;
  message: string;
  document_id: number | null;
  job_id: number | null;
  details: Record<string, unknown>;
  resolved: boolean;
}
