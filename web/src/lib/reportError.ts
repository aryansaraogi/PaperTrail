const reported = new Set<string>();

/** Send a browser error to the issue log. Each distinct error is sent once per page load. */
export function reportError(message: string, stack?: string | null) {
  // Browsers raise this harmless notice as an error when a layout settles late.
  if (reported.has(message) || message.startsWith('ResizeObserver loop')) return;
  reported.add(message);
  fetch('/api/issues', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      message: message.slice(0, 2000) || 'Unknown error',
      stack: stack?.slice(0, 8000) ?? null,
      url: location.pathname,
    }),
    // Reporting must not itself cause an error: the API may be what is down.
  }).catch(() => {});
}

export function installErrorReporting() {
  window.addEventListener('error', (event) => reportError(event.message, event.error?.stack));
  window.addEventListener('unhandledrejection', (event) => {
    const reason: unknown = event.reason;
    reportError(
      reason instanceof Error ? reason.message : String(reason),
      reason instanceof Error ? reason.stack : null,
    );
  });
}
