import { useQuery } from '@tanstack/react-query';
import { NavLink, Outlet } from 'react-router-dom';
import { api, type Health } from '../lib/api';
import { useTheme } from '../lib/theme';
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

function StatusChips() {
  const { data, isError } = useQuery({
    queryKey: ['health'],
    queryFn: () => api<Health>('/health'),
    refetchInterval: 10_000,
  });
  if (isError) return <Pill tone="bad">API not reachable</Pill>;
  if (!data) return <Pill>Checking…</Pill>;
  return (
    <>
      {!data.db.ok && <Pill tone="bad">Database down</Pill>}
      {data.db.ok && !data.worker.ok && <Pill tone="bad">Worker not running</Pill>}
      <Pill tone={CLAUDE_TONE[data.claude.status] ?? 'neutral'}>{data.claude.message}</Pill>
    </>
  );
}

export function Layout() {
  const [dark, toggleTheme] = useTheme();
  return (
    <div className="flex h-screen flex-col md:flex-row">
      <nav className="flex shrink-0 gap-1 overflow-x-auto border-b border-line bg-panel p-3 md:w-48 md:flex-col md:border-r md:border-b-0">
        <span className="px-3 py-2 text-base font-semibold">PaperTrail</span>
        {NAV.map(([to, label]) => (
          <NavLink
            key={to}
            to={to}
            end={to === '/'}
            className={({ isActive }) =>
              `rounded-md px-3 py-2 font-medium ${
                isActive
                  ? 'bg-accent-soft text-accent'
                  : 'text-muted hover:bg-sunken hover:text-ink'
              }`
            }
          >
            {label}
          </NavLink>
        ))}
      </nav>
      <div className="flex min-w-0 flex-1 flex-col">
        <div className="flex items-center justify-end gap-2 border-b border-line bg-panel px-4 py-2">
          <StatusChips />
          <Button variant="ghost" onClick={toggleTheme}>
            {dark ? 'Light' : 'Dark'}
          </Button>
        </div>
        <main className="flex-1 overflow-y-auto p-6">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
