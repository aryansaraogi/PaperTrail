# Decisions

Choices made while building where `SPEC.md` was ambiguous, or where it had to bend.

## Setup

- **API port is 8010 (`API_PORT`), not 8000.** Port 8000 is commonly taken by other local projects.
- **`127.0.0.1` instead of `localhost` in database URLs.** Windows tries IPv6 first and stalls on every new connection.
- **Postgres, API and web listen on loopback only.** The app has no auth.
- **`CLAUDE_BIN` falls back to the copy bundled with the VS Code extension** when `claude` is not on PATH. Tesseract and Poppler are also looked up in their default install locations.
- **Comments in `.env.example` sit on their own lines.** `CLAUDE_MODEL=   # optional` would set the model to the comment text.
- **Extra table `system_state`** (key/value): worker heartbeat, Claude health, queue pause. The spec needs this state in the UI but names no table for it.
- **Version pins forced by React 18:** `react-pdf` 10 (11 needs React 19). `vitest` 3, because npm 10 crashes resolving `vitest` 4's peer dependencies.

## Schema

- **`invoices.subtotal` and `tax_amount` are nullable.** Some invoices print only a total, and a required column would push the agent to invent a number.
- **`field_provenance.source`** (`agent` / `human`) added; the review API (§9.1) needs it.
- **`field_provenance.extraction_run_id` is nullable**, because the MCP servers can also be used directly from Claude Desktop, outside a pipeline run.
- **`jobs.rate_limit_hits`** added. Rate limits back off on their own schedule without using up attempts.
- **Deleting a document keeps its vendors.** Vendors are shared between documents.
