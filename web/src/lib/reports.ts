import { api } from './api';

export type Kind = 'xlsx' | 'docx' | 'pdf';
export const KIND_NAME: Record<Kind, string> = { xlsx: 'Excel', docx: 'Word', pdf: 'PDF' };

export interface Report {
  id: number;
  template: string;
  title: string;
  kind: Kind;
  params: Record<string, unknown>;
  status: 'pending' | 'ready' | 'failed';
  error: string | null;
  created_at: string;
}

export interface Template {
  name: string;
  title: string;
  description: string;
  kinds: Kind[];
  params: Record<string, unknown>;
}

export interface Schedule {
  id: number;
  template: string;
  title: string;
  kind: Kind;
  params: Record<string, unknown>;
  cron: string;
  enabled: boolean;
  last_run_at: string | null;
  next_run_at: string | null;
}

/** Wait for the worker to finish a report. Rejects if it fails or takes too long. */
export async function waitForReport(id: number): Promise<Report> {
  for (let attempt = 0; attempt < 60; attempt++) {
    const report = await api<Report>(`/reports/${id}`);
    if (report.status === 'ready') return report;
    if (report.status === 'failed') throw new Error(report.error ?? 'The report failed');
    await new Promise((resolve) => setTimeout(resolve, 700));
  }
  throw new Error('This is taking long. The file will appear under Reports once it is ready.');
}

export function download(id: number) {
  location.assign(`/api/reports/${id}/download`);
}

export const PERIODS: Record<string, string> = {
  this_month: 'This month',
  last_month: 'Last month',
  this_quarter: 'This quarter',
  last_7_days: 'Last 7 days',
  last_30_days: 'Last 30 days',
};

const DAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
const DAY_NAMES = ['sun', 'mon', 'tue', 'wed', 'thu', 'fri', 'sat'];

/** "0 8 * * mon" -> "Every Monday at 08:00". Unusual expressions are shown as they are. */
export function describeCron(cron: string): string {
  const [minute = '', hour = '', day, month, weekday = ''] = cron.split(/\s+/);
  if (!/^\d+$/.test(minute) || !/^\d+$/.test(hour) || month !== '*') return cron;
  const time = `${hour.padStart(2, '0')}:${minute.padStart(2, '0')}`;
  if (day === '*' && weekday === '*') return `Every day at ${time}`;
  const index = /^[0-7]$/.test(weekday) ? Number(weekday) % 7 : DAY_NAMES.indexOf(weekday);
  if (day === '*' && index >= 0) return `Every ${DAYS[index]} at ${time}`;
  if (weekday === '*' && /^\d+$/.test(day ?? '')) return `On day ${day} of each month at ${time}`;
  return cron;
}

export function describeParams(params: Record<string, unknown>): string {
  if (params.period) return PERIODS[String(params.period)] ?? String(params.period);
  if (params.month) return PERIODS[String(params.month)] ?? String(params.month);
  if (params.within_days) return `Within ${params.within_days} days`;
  if (params.date_from) return `${params.date_from} to ${params.date_to}`;
  return '';
}
