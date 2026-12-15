import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from 'react';
import type { Tone } from '../components/ui';

interface Toast {
  id: number;
  text: string;
  tone: Tone;
}

type Notify = (text: string, tone?: Tone) => void;

const ToastContext = createContext<Notify>(() => {});
const VISIBLE = 4;
const EDGE: Record<Tone, string> = {
  neutral: 'border-l-muted',
  accent: 'border-l-accent',
  ok: 'border-l-ok',
  warn: 'border-l-warn',
  bad: 'border-l-bad',
};

let nextId = 1;

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);

  const dismiss = useCallback(
    (id: number) => setToasts((current) => current.filter((toast) => toast.id !== id)),
    [],
  );
  const notify = useCallback<Notify>(
    (text, tone = 'neutral') => {
      const id = nextId++;
      setToasts((current) => [...current.slice(1 - VISIBLE), { id, text, tone }]);
      setTimeout(() => dismiss(id), tone === 'bad' ? 9000 : 5000);
    },
    [dismiss],
  );

  return (
    <ToastContext.Provider value={useMemo(() => notify, [notify])}>
      {children}
      <div
        role="status"
        className="pointer-events-none fixed bottom-4 left-1/2 z-50 flex w-96 max-w-[calc(100vw-2rem)] -translate-x-1/2 flex-col gap-2"
      >
        {toasts.map((toast) => (
          <button
            key={toast.id}
            type="button"
            title="Dismiss"
            onClick={() => dismiss(toast.id)}
            className={`pointer-events-auto rounded-md border border-l-4 border-line bg-panel px-4 py-3 text-left shadow-lg ${EDGE[toast.tone]}`}
          >
            {toast.text}
          </button>
        ))}
      </div>
    </ToastContext.Provider>
  );
}

export const useToast = () => useContext(ToastContext);
