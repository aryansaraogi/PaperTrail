import { useQuery } from '@tanstack/react-query';
import { useCallback, useState } from 'react';
import { NavLink, Outlet, useLocation } from 'react-router-dom';
import { api, type Health } from '../lib/api';
import { useServerEvents } from '../lib/events';
import { useTheme } from '../lib/theme';
import { ErrorBoundary } from './ErrorBoundary';
import { IssuePanel, useUnresolvedCount } from './IssuePanel';
import { Button, Pill, type Tone } from './ui';

const NAV = [
  ['/', 'Inbox'],
  ['/data', 'Data'],
  ['/review', 'Review'],
  ['/ask', 'Ask'],
  ['/reports', 'Reports'],
] as const;

const CLAUDE_TONE: Record<string, Tone> = {
  ready: 'ok',
  rate_limited: 'warn',
  not_logged_in: 'bad',
  not_installed: 'bad',
  error: 'bad',
};

const BANNER: Record<string, string> = {
  not_logged_in:
    'Claude Code is not logged in. Run `claude` once in a terminal and sign in. Waiting documents then continue by themselves.',
  not_installed:
    'Claude Code was not found. Install it, or set CLAUDE_BIN in .env, then restart the worker.',
};

export function Layout() {
  const [dark, toggleTheme] = useTheme();
  const [issuesOpen, setIssuesOpen] = useState(false);
  const closeIssues = useCallback(() => setIssuesOpen(false), []);
  const unresolved = useUnresolvedCount();
  const { pathname } = useLocation();
  const { data: health, isError } = useQuery({
    queryKey: ['health'],
    queryFn: () => api<Health>('/health'),
    refetchInterval: 10_000,
  });
  useServerEvents();

  const { data: review } = useQuery({
    queryKey: ['review', 'count'],
    queryFn: () => api<{ total: number }>('/review?limit=1'),
  });
  const banner = health && BANNER[health.claude.status];

  return (
    <div className="flex h-screen flex-col md:flex-row">
      <nav className="flex shrink-0 gap-1 overflow-x-auto border-b border-line bg-panel p-3 md:w-48 md:flex-col md:border-r md:border-b-0">
        <span className="px-3 py-2 text-base font-semibold">PaperTrail</span>
        {NAV.map(([to, name]) => (
          <NavLink
            key={to}
            to={to}
            end={to === '/'}
            className={({ isActive }) =>
              `flex items-center justify-between gap-2 rounded-md px-3 py-2 font-medium ${
                isActive
                  ? 'bg-accent-soft text-accent'
                  : 'text-muted hover:bg-sunken hover:text-ink'
              }`
            }
          >
            {name}
            {name === 'Review' && !!review?.total && (
              <span className="rounded-full bg-warn-soft px-2 text-xs text-warn tabular-nums">
                {review.total}
              </span>
            )}
          </NavLink>
        ))}
      </nav>
      <div className="flex min-h-0 min-w-0 flex-1 flex-col">
        <div className="flex flex-wrap items-center justify-end gap-2 border-b border-line bg-panel px-4 py-2">
          {isError && <Pill tone="bad">API not reachable</Pill>}
          {health && !health.db.ok && <Pill tone="bad">Database down</Pill>}
          {health?.db.ok && !health.worker.ok && <Pill tone="bad">Worker not running</Pill>}
          {health?.worker.ok && (
            <Pill tone={CLAUDE_TONE[health.claude.status] ?? 'neutral'}>
              {health.claude.message}
            </Pill>
          )}
          <Button variant="ghost" onClick={() => setIssuesOpen(!issuesOpen)}>
            Issues
            {unresolved > 0 && (
              <span className="rounded-full bg-bad-soft px-2 text-xs text-bad tabular-nums">
                {unresolved}
              </span>
            )}
          </Button>
          <Button variant="ghost" onClick={toggleTheme}>
            {dark ? 'Light' : 'Dark'}
          </Button>
        </div>
        {banner && <p className="bg-bad-soft px-6 py-2.5 text-bad">{banner}</p>}
        <main className="min-h-0 flex-1 overflow-y-auto p-6">
          <ErrorBoundary key={pathname}>
            <Outlet />
          </ErrorBoundary>
        </main>
      </div>
      {issuesOpen && <IssuePanel onClose={closeIssues} />}
    </div>
  );
}
