export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly code?: string,
  ) {
    super(message);
  }
}

export async function api<T>(
  path: string,
  init: RequestInit & { json?: unknown } = {},
): Promise<T> {
  const { json, ...rest } = init;
  const response = await fetch(`/api${path}`, {
    ...rest,
    ...(json !== undefined && {
      method: rest.method ?? 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(json),
    }),
  });
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    const detail = body?.detail;
    throw new ApiError(
      typeof detail === 'string'
        ? detail
        : (detail?.message ?? `Request failed (${response.status})`),
      response.status,
      detail?.error_code,
    );
  }
  return response.status === 204 ? (undefined as T) : response.json();
}

export interface Health {
  ok: boolean;
  db: { ok: boolean; error?: string };
  worker: { ok: boolean; last_seen: string | null };
  claude: { status: string; message: string; version?: string; retry_at?: string };
}
