import type { Tone } from '../components/ui';

const ACRONYMS: Record<string, string> = { po: 'PO', gstin: 'GSTIN', id: 'ID', pdf: 'PDF' };

/** purchase_order_items -> "Purchase order items", po_number -> "PO number" */
export function label(name: string): string {
  const words = name
    .replace(/_id$/, '')
    .split('_')
    .map((word) => ACRONYMS[word] ?? word);
  const text = words.join(' ');
  return text.charAt(0).toUpperCase() + text.slice(1);
}

const amount = new Intl.NumberFormat('en-IN', {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});
const plainNumber = new Intl.NumberFormat('en-IN', { maximumFractionDigits: 3 });
const COUNTED = /count|quantity|line_no|rate|rank|percent|share|days|number|^id$/;
const MONEY = /amount|total|spend|price|value|subtotal|tax|cost|sum|avg|average|paid/;

/** Amounts get two decimals. Counts, ranks and rates keep the decimals they have. */
function isMoney(column: string, value: number): boolean {
  if (COUNTED.test(column)) return false;
  return MONEY.test(column) || !Number.isInteger(value);
}

export function formatCell(value: unknown, column = ''): string {
  if (value === null || value === undefined || value === '') return '—';
  if (Array.isArray(value)) return value.length ? value.join(', ') : '—';
  if (typeof value === 'number') {
    if (/year/.test(column)) return String(value);
    return (isMoney(column, value) ? amount : plainNumber).format(value);
  }
  if (typeof value === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(value)) return formatDate(value);
  return String(value);
}

/** Dates without a time must not shift with the time zone, so they are read as UTC. */
export function formatDate(value: string): string {
  return new Date(`${value}T00:00:00Z`).toLocaleDateString('en-GB', {
    day: 'numeric',
    month: 'short',
    year: 'numeric',
    timeZone: 'UTC',
  });
}

export function formatTime(value: string): string {
  const date = new Date(value);
  const time = date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  return date.toDateString() === new Date().toDateString()
    ? time
    : `${date.toLocaleDateString('en-GB', { day: 'numeric', month: 'short' })}, ${time}`;
}

export function formatDuration(ms: number | null): string {
  if (ms === null) return '—';
  const seconds = Math.round(ms / 1000);
  return seconds < 60 ? `${seconds} s` : `${Math.floor(seconds / 60)} min ${seconds % 60} s`;
}

export function formatCost(usd: number | null): string {
  return usd === null ? '—' : `$${usd.toFixed(usd < 0.1 ? 3 : 2)}`;
}

export const STATUS: Record<string, { text: string; tone: Tone; busy?: boolean }> = {
  queued: { text: 'Queued', tone: 'neutral' },
  parsing: { text: 'Reading', tone: 'accent', busy: true },
  classifying: { text: 'Classifying', tone: 'accent', busy: true },
  extracting: { text: 'Extracting', tone: 'accent', busy: true },
  validating: { text: 'Checking', tone: 'accent', busy: true },
  stored: { text: 'Stored', tone: 'ok' },
  needs_review: { text: 'Needs review', tone: 'warn' },
  failed: { text: 'Failed', tone: 'bad' },
};

export const REASON: Record<string, string> = {
  low_confidence: 'Low confidence',
  validation_failed: 'Failed check',
  unmatched_quote: 'Source not confirmed',
  possible_duplicate: 'Possible duplicate',
  unknown_doc_type: 'Unclear document type',
};
