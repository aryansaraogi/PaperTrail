import { useMutation } from '@tanstack/react-query';
import { useState, type FormEvent } from 'react';
import { Button, inputClass, PageHeader, Skeleton } from '../components/ui';
import { api } from '../lib/api';
import { formatCell, label } from '../lib/format';
import { download, KIND_NAME, waitForReport, type Kind } from '../lib/reports';
import { useToast } from '../lib/toasts';

interface Answer {
  question: string;
  sql: string;
  explanation: string;
  columns: string[];
  rows: unknown[][];
  row_count: number;
  truncated: boolean;
}

const EXAMPLES = [
  'Top 5 vendors by spend this quarter',
  'Invoices over ₹1,00,000 without a PO number',
  'Invoices due in the next 30 days',
  'Monthly spend this year',
];

const KEYWORDS =
  /\b(select|from|where|join|left|right|inner|outer|full|cross|on|group by|order by|having|limit|offset|as|and|or|not|in|is|null|case|when|then|else|end|with|union|all|distinct|between|like|ilike|asc|desc|over|partition by|filter|interval|date|nulls|last|first|exists|cast|true|false)\b/i;
const TOKENS = new RegExp(
  `('(?:[^']|'')*')|(--.*)|\\b(\\d+(?:\\.\\d+)?)\\b|${KEYWORDS.source}`,
  'gi',
);

function Sql({ code }: { code: string }) {
  const parts = [];
  let end = 0;
  for (const match of code.matchAll(TOKENS)) {
    const [text, string, comment, number] = match;
    const color = string
      ? 'text-ok'
      : comment
        ? 'text-muted'
        : number
          ? 'text-warn'
          : 'text-accent font-semibold';
    parts.push(
      code.slice(end, match.index),
      <span key={match.index} className={color}>
        {text}
      </span>,
    );
    end = match.index + text.length;
  }
  parts.push(code.slice(end));
  return (
    <pre className="overflow-x-auto rounded-md bg-sunken p-3 font-mono text-xs whitespace-pre-wrap">
      {parts}
    </pre>
  );
}

export function Ask() {
  const [question, setQuestion] = useState('');
  const ask = useMutation({
    mutationFn: (text: string) => api<Answer>('/ask', { json: { question: text } }),
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (question.trim().length >= 3) ask.mutate(question.trim());
  };

  return (
    <div className="mx-auto max-w-4xl">
      <PageHeader title="Ask" description="Ask about your data in plain English." />
      <form onSubmit={submit} className="flex gap-2">
        <input
          autoFocus
          aria-label="Question"
          value={question}
          maxLength={1000}
          onChange={(event) => setQuestion(event.target.value)}
          placeholder="Which vendors did we pay the most this year?"
          className={`min-w-0 flex-1 ${inputClass} py-2.5`}
        />
        <Button
          type="submit"
          variant="primary"
          disabled={ask.isPending || question.trim().length < 3}
        >
          {ask.isPending ? 'Working…' : 'Ask'}
        </Button>
      </form>
      <div className="mt-3 flex flex-wrap gap-2">
        {EXAMPLES.map((example) => (
          <button
            key={example}
            type="button"
            disabled={ask.isPending}
            onClick={() => {
              setQuestion(example);
              ask.mutate(example);
            }}
            className="rounded-full border border-line bg-panel px-3 py-1 text-muted hover:bg-sunken hover:text-ink disabled:opacity-50"
          >
            {example}
          </button>
        ))}
      </div>

      <div className="mt-8" aria-live="polite">
        {ask.isPending && (
          <>
            <p className="mb-3 text-muted">
              Claude is writing a query. This usually takes 15 to 30 seconds.
            </p>
            <Skeleton className="h-48" />
          </>
        )}
        {ask.isError && (
          <p className="rounded-md bg-bad-soft px-4 py-3 text-bad">{ask.error.message}</p>
        )}
        {ask.data && !ask.isPending && <AnswerView answer={ask.data} />}
      </div>
    </div>
  );
}

function AnswerView({ answer }: { answer: Answer }) {
  const notify = useToast();
  const exporting = useMutation({
    mutationFn: async (kind: Kind) => {
      const { report_id } = await api<{ report_id: number }>('/ask/export', {
        json: { title: answer.question.slice(0, 200), sql: answer.sql, kind },
      });
      return waitForReport(report_id);
    },
    onSuccess: (report) => download(report.id),
    onError: (error) => notify(error.message, 'bad'),
  });
  const numeric = answer.columns.map((_, i) =>
    answer.rows.every((row) => row[i] === null || typeof row[i] === 'number'),
  );

  return (
    <section>
      <h2 className="font-semibold">{answer.question}</h2>
      <p className="mt-1 mb-4 max-w-prose">{answer.explanation}</p>
      {answer.rows.length > 0 ? (
        <div className="max-h-[60vh] overflow-auto rounded-lg border border-line bg-panel">
          <table className="w-full text-left">
            <thead className="sticky top-0 border-b border-line bg-panel text-xs text-muted">
              <tr>
                {answer.columns.map((column, i) => (
                  <th
                    key={i}
                    className={`px-4 py-2.5 font-medium whitespace-nowrap ${numeric[i] ? 'text-right' : ''}`}
                  >
                    {label(column)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {answer.rows.map((row, r) => (
                <tr key={r}>
                  {row.map((value, c) => (
                    <td
                      key={c}
                      className={`px-4 py-2 ${numeric[c] ? 'text-right tabular-nums' : ''}`}
                    >
                      {formatCell(value, answer.columns[c])}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="rounded-lg border border-dashed border-line px-4 py-8 text-center text-muted">
          No rows match this question.
        </p>
      )}
      {answer.truncated && (
        <p className="mt-2 text-muted">
          Showing the first {answer.row_count} rows. An export holds up to 5,000.
        </p>
      )}
      {answer.rows.length > 0 && (
        <div className="mt-4 flex flex-wrap items-center gap-2">
          <span className="text-muted">
            {exporting.isPending ? 'Creating the file…' : 'Export as'}
          </span>
          {(Object.keys(KIND_NAME) as Kind[]).map((kind) => (
            <Button
              key={kind}
              disabled={exporting.isPending}
              onClick={() => exporting.mutate(kind)}
            >
              {KIND_NAME[kind]}
            </Button>
          ))}
        </div>
      )}
      <details className="mt-4">
        <summary className="cursor-pointer text-muted">Show the SQL</summary>
        <div className="mt-2">
          <Sql code={answer.sql} />
        </div>
      </details>
    </section>
  );
}
