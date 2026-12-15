import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import {
  Button,
  EmptyState,
  ErrorState,
  inputClass,
  PageHeader,
  Pill,
  Select,
  Skeleton,
} from '../components/ui';
import { api } from '../lib/api';
import { formatTime } from '../lib/format';
import {
  describeCron,
  describeParams,
  KIND_NAME,
  PERIODS,
  type Kind,
  type Report,
  type Schedule,
  type Template,
} from '../lib/reports';
import { useToast } from '../lib/toasts';

export function Reports() {
  const [tab, setTab] = useState<'files' | 'schedules'>('files');
  const [chosen, setChosen] = useState<string | null>(null);
  const templates = useQuery({
    queryKey: ['report-templates'],
    queryFn: () => api<Template[]>('/reports/templates'),
    staleTime: Infinity,
  });
  const template = templates.data?.find(({ name }) => name === chosen);

  return (
    <div className="mx-auto max-w-5xl">
      <PageHeader title="Reports" description="Excel, Word and PDF reports from your data." />
      {templates.isPending && <Skeleton className="h-40" />}
      {templates.isError && <ErrorState error={templates.error} onRetry={templates.refetch} />}
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {templates.data?.map(({ name, title, description }) => (
          <button
            key={name}
            type="button"
            aria-pressed={name === chosen}
            onClick={() => setChosen(name === chosen ? null : name)}
            className={`rounded-lg border bg-panel p-4 text-left hover:border-accent ${
              name === chosen ? 'border-accent ring-1 ring-accent' : 'border-line'
            }`}
          >
            <span className="font-semibold">{title}</span>
            <span className="mt-1 block text-muted">{description}</span>
          </button>
        ))}
      </div>
      {template && (
        <RequestForm
          key={template.name}
          template={template}
          onDone={(scheduled) => {
            setChosen(null);
            setTab(scheduled ? 'schedules' : 'files');
          }}
        />
      )}

      <div role="tablist" className="mt-10 mb-4 flex gap-1">
        {(
          [
            ['files', 'Created reports'],
            ['schedules', 'Schedules'],
          ] as const
        ).map(([name, title]) => (
          <button
            key={name}
            type="button"
            role="tab"
            aria-selected={tab === name}
            onClick={() => setTab(name)}
            className={`rounded-md px-3 py-1.5 font-medium ${
              tab === name ? 'bg-accent-soft text-accent' : 'text-muted hover:bg-sunken'
            }`}
          >
            {title}
          </button>
        ))}
      </div>
      {tab === 'files' ? <ReportList /> : <ScheduleList />}
    </div>
  );
}

const isoDate = (date: Date) =>
  [date.getFullYear(), date.getMonth() + 1, date.getDate()]
    .map((part) => String(part).padStart(2, '0'))
    .join('-');

function RequestForm({
  template,
  onDone,
}: {
  template: Template;
  onDone: (scheduled: boolean) => void;
}) {
  const queryClient = useQueryClient();
  const notify = useToast();
  const today = new Date();
  const [period, setPeriod] = useState('this_month');
  const [from, setFrom] = useState(isoDate(new Date(today.getFullYear(), 0, 1)));
  const [to, setTo] = useState(isoDate(today));
  const [month, setMonth] = useState('this_month');
  const [pickedMonth, setPickedMonth] = useState(isoDate(today).slice(0, 7));
  const [days, setDays] = useState('90');
  const [kind, setKind] = useState<Kind>(template.kinds[0]!);
  const [repeat, setRepeat] = useState('once');
  const [time, setTime] = useState('08:00');
  const [weekday, setWeekday] = useState('mon');

  const params: Record<string, unknown> = {};
  if ('period' in template.params)
    Object.assign(params, period === 'custom' ? { date_from: from, date_to: to } : { period });
  if ('month' in template.params) params.month = month === 'custom' ? pickedMonth : month;
  if ('within_days' in template.params) params.within_days = Number(days);

  const [hour, minute] = time.split(':').map(Number);
  const cron = {
    daily: `${minute} ${hour} * * *`,
    weekly: `${minute} ${hour} * * ${weekday}`,
    monthly: `${minute} ${hour} 1 * *`,
  }[repeat];

  const create = useMutation({
    mutationFn: () =>
      api(cron ? '/report-schedules' : '/reports', {
        json: { template: template.name, kind, params, ...(cron && { cron }) },
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: [cron ? 'schedules' : 'reports'] });
      if (cron) notify('The schedule is set', 'ok');
      onDone(!!cron);
    },
    onError: (error) => notify(error.message, 'bad'),
  });

  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        create.mutate();
      }}
      className="mt-4 flex flex-wrap items-end gap-4 rounded-lg border border-line bg-panel p-4"
    >
      {'period' in template.params && (
        <Field title="Period">
          <Select label="Period" value={period} onChange={setPeriod}>
            {Object.entries(PERIODS).map(([value, name]) => (
              <option key={value} value={value}>
                {name}
              </option>
            ))}
            <option value="custom">Choose dates</option>
          </Select>
        </Field>
      )}
      {'period' in template.params && period === 'custom' && (
        <>
          <Field title="From">
            <input
              type="date"
              required
              value={from}
              max={to}
              onChange={(event) => setFrom(event.target.value)}
              className={inputClass}
            />
          </Field>
          <Field title="To">
            <input
              type="date"
              required
              value={to}
              min={from}
              onChange={(event) => setTo(event.target.value)}
              className={inputClass}
            />
          </Field>
        </>
      )}
      {'month' in template.params && (
        <Field title="Month">
          <Select label="Month" value={month} onChange={setMonth}>
            <option value="this_month">This month</option>
            <option value="last_month">Last month</option>
            <option value="custom">Choose a month</option>
          </Select>
        </Field>
      )}
      {'month' in template.params && month === 'custom' && (
        <Field title="Which month">
          <input
            type="month"
            required
            value={pickedMonth}
            onChange={(event) => setPickedMonth(event.target.value)}
            className={inputClass}
          />
        </Field>
      )}
      {'within_days' in template.params && (
        <Field title="Ending within (days)">
          <input
            type="number"
            required
            min={1}
            max={3650}
            value={days}
            onChange={(event) => setDays(event.target.value)}
            className={`w-28 ${inputClass}`}
          />
        </Field>
      )}
      <Field title="Format">
        <Select label="Format" value={kind} onChange={(value) => setKind(value as Kind)}>
          {template.kinds.map((value) => (
            <option key={value} value={value}>
              {KIND_NAME[value]}
            </option>
          ))}
        </Select>
      </Field>
      <Field title="When">
        <Select label="When" value={repeat} onChange={setRepeat}>
          <option value="once">Once, now</option>
          <option value="daily">Every day</option>
          <option value="weekly">Every week</option>
          <option value="monthly">On the 1st of each month</option>
        </Select>
      </Field>
      {repeat === 'weekly' && (
        <Field title="Day">
          <Select label="Day" value={weekday} onChange={setWeekday}>
            <option value="mon">Monday</option>
            <option value="tue">Tuesday</option>
            <option value="wed">Wednesday</option>
            <option value="thu">Thursday</option>
            <option value="fri">Friday</option>
            <option value="sat">Saturday</option>
            <option value="sun">Sunday</option>
          </Select>
        </Field>
      )}
      {cron && (
        <Field title="Time">
          <input
            type="time"
            required
            value={time}
            onChange={(event) => setTime(event.target.value)}
            className={inputClass}
          />
        </Field>
      )}
      <Button type="submit" variant="primary" disabled={create.isPending}>
        {cron ? 'Create schedule' : 'Generate'}
      </Button>
    </form>
  );
}

function Field({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <label className="flex flex-col gap-1">
      <span className="text-xs text-muted">{title}</span>
      {children}
    </label>
  );
}

function ReportList() {
  const reports = useQuery({
    queryKey: ['reports'],
    queryFn: () => api<{ items: Report[] }>('/reports'),
  });
  if (reports.isPending) return <Skeleton className="h-40" />;
  if (reports.isError) return <ErrorState error={reports.error} onRetry={reports.refetch} />;
  if (reports.data.items.length === 0)
    return <EmptyState title="No reports yet">Choose a report above to create one.</EmptyState>;
  return (
    <ul className="divide-y divide-line rounded-lg border border-line bg-panel">
      {reports.data.items.map((report) => (
        <li key={report.id} className="flex flex-wrap items-center gap-x-4 gap-y-1 px-4 py-3">
          <div className="min-w-0 flex-1">
            <p className="truncate font-medium">{report.title}</p>
            <p className="text-muted">
              {[
                KIND_NAME[report.kind],
                describeParams(report.params),
                formatTime(report.created_at),
              ]
                .filter(Boolean)
                .join(' · ')}
            </p>
            {report.error && <p className="text-bad">{report.error}</p>}
          </div>
          {report.status === 'ready' && (
            <a
              href={`/api/reports/${report.id}/download`}
              download
              className="font-medium text-accent hover:underline"
            >
              Download
            </a>
          )}
          {report.status === 'pending' && <Pill tone="accent">Creating…</Pill>}
          {report.status === 'failed' && <Pill tone="bad">Failed</Pill>}
        </li>
      ))}
    </ul>
  );
}

function ScheduleList() {
  const queryClient = useQueryClient();
  const notify = useToast();
  const schedules = useQuery({
    queryKey: ['schedules'],
    queryFn: () => api<Schedule[]>('/report-schedules'),
  });
  const change = useMutation({
    mutationFn: ({ id, enabled }: { id: number; enabled?: boolean }) =>
      enabled === undefined
        ? api(`/report-schedules/${id}`, { method: 'DELETE' })
        : api(`/report-schedules/${id}`, { method: 'PATCH', json: { enabled } }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['schedules'] }),
    onError: (error) => notify(error.message, 'bad'),
  });
  if (schedules.isPending) return <Skeleton className="h-40" />;
  if (schedules.isError) return <ErrorState error={schedules.error} onRetry={schedules.refetch} />;
  if (schedules.data.length === 0)
    return (
      <EmptyState title="No schedules yet">
        Choose a report above, then pick how often to create it.
      </EmptyState>
    );
  return (
    <>
      <ul className="divide-y divide-line rounded-lg border border-line bg-panel">
        {schedules.data.map((schedule) => (
          <li key={schedule.id} className="flex flex-wrap items-center gap-x-4 gap-y-1 px-4 py-3">
            <div className="min-w-0 flex-1">
              <p className="font-medium">
                {schedule.title} <span className="font-normal">{KIND_NAME[schedule.kind]}</span>
              </p>
              <p className="text-muted">
                {[
                  describeCron(schedule.cron),
                  describeParams(schedule.params),
                  schedule.next_run_at && `next ${formatTime(schedule.next_run_at)}`,
                ]
                  .filter(Boolean)
                  .join(' · ')}
              </p>
            </div>
            {!schedule.enabled && <Pill>Paused</Pill>}
            <Button
              disabled={change.isPending}
              onClick={() => change.mutate({ id: schedule.id, enabled: !schedule.enabled })}
            >
              {schedule.enabled ? 'Pause' : 'Resume'}
            </Button>
            <Button
              variant="danger"
              disabled={change.isPending}
              onClick={() => change.mutate({ id: schedule.id })}
            >
              Delete
            </Button>
          </li>
        ))}
      </ul>
      <p className="mt-2 text-muted">Schedules run while PaperTrail is running.</p>
    </>
  );
}
