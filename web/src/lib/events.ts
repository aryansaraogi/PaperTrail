import { useQueryClient } from '@tanstack/react-query';
import { useEffect } from 'react';
import type { DocStatus } from './api';
import { useToast } from './toasts';

type ServerEvent =
  | {
      type: 'document.status';
      data: { document_id: number; status: DocStatus | 'deleted'; filename: string };
    }
  | { type: 'job.update'; data: { job_id: number; status: string } }
  | { type: 'issue.created'; data: { severity: string; message: string } }
  | { type: 'report.ready'; data: { report_id: number; status: string; title: string } };

const AFFECTED: Record<ServerEvent['type'], string[]> = {
  'document.status': ['documents', 'document', 'tables', 'table', 'record', 'review'],
  'job.update': ['health', 'document'],
  'issue.created': ['issues'],
  'report.ready': ['reports'],
};

/** Keeps every page current: server events mark the affected queries as outdated. */
export function useServerEvents() {
  const queryClient = useQueryClient();
  const notify = useToast();

  useEffect(() => {
    const outdated = new Set<string>();
    let timer: ReturnType<typeof setTimeout> | undefined;
    // A batch of uploads sends many events at once. Collect them into one refetch.
    const refresh = (keys: string[]) => {
      keys.forEach((key) => outdated.add(key));
      timer ??= setTimeout(() => {
        outdated.forEach((key) => queryClient.invalidateQueries({ queryKey: [key] }));
        outdated.clear();
        timer = undefined;
      }, 250);
    };

    let connectedBefore = false;
    const source = new EventSource('/api/events');
    source.onopen = () => {
      // Events sent while disconnected are lost, so start from fresh data.
      if (connectedBefore) queryClient.invalidateQueries();
      connectedBefore = true;
    };
    source.onmessage = (message) => {
      const event = JSON.parse(message.data) as ServerEvent;
      refresh(AFFECTED[event.type] ?? []);
      if (event.type === 'document.status') {
        const { status, filename } = event.data;
        if (status === 'stored') notify(`${filename} is stored`, 'ok');
        if (status === 'needs_review') notify(`${filename} needs review`, 'warn');
        if (status === 'failed') notify(`${filename} could not be processed`, 'bad');
      } else if (event.type === 'issue.created' && event.data.severity === 'error') {
        notify(event.data.message, 'bad');
      } else if (event.type === 'report.ready') {
        const ready = event.data.status === 'ready';
        notify(
          ready ? `${event.data.title} is ready` : `${event.data.title} could not be created`,
          ready ? 'ok' : 'bad',
        );
      }
    };
    return () => {
      source.close();
      clearTimeout(timer);
    };
  }, [queryClient, notify]);
}
