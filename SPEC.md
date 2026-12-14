# PaperTrail: Build Specification

> **For Claude Code:** This is the full spec for the project. Build it **phase by phase** (see §14). After each phase, run the tests and the acceptance checks for that phase before moving on. Never mark a phase done while tests fail. If something in this spec is ambiguous, pick the simplest option that meets the acceptance criteria and note the decision in `DECISIONS.md`.

---

## 1. What we're building

**PaperTrail** is a localhost web app where AI agents turn unstructured business documents (invoices, receipts, purchase orders, contracts) into a **validated PostgreSQL relational database**.

- The user drops PDFs or images into the web UI, or into a watched `inbox/` folder.
- A background worker runs an automatic agent pipeline: **Intake → Extract → Validate → Store / Review**.
- Agents work **only through custom MCP servers** (document parsing, safe database access, report generation).
- The agent runtime is **Claude Code in headless mode** (`claude -p`), using the user's existing Claude Code login. No API key is required.
- Every stored value records **where it came from** (document, page, bounding box).
- Users can ask questions in plain English (translated to read-only SQL) and generate **Excel / Word / PDF reports** from the database.
- An **Issue log** panel shows every failure, even when the app is otherwise working.

**One-line pitch:** "Drop a folder of invoices. Agents turn them into a clean, queryable database, and every value links back to the exact spot on the PDF."

### Non-goals (v1)
- No user accounts or auth (single local user).
- No cloud deployment.
- No handwriting recognition.
- No editing of the original documents.

---

## 2. Tech stack (fixed; don't substitute without logging it in DECISIONS.md)

| Layer | Choice |
|---|---|
| Language (backend, worker, MCP servers) | Python 3.12 |
| Package manager | `uv` (one workspace, `pyproject.toml`) |
| API | FastAPI + Uvicorn, Pydantic v2 |
| ORM / migrations | SQLAlchemy 2.0 (typed, `Mapped[]`) + Alembic |
| Database | PostgreSQL 16 (Docker) |
| Job queue | Postgres table + `SELECT … FOR UPDATE SKIP LOCKED` (no Redis) |
| MCP servers | Official MCP Python SDK (`mcp`, `FastMCP`), **stdio** transport |
| Agent runtime | Claude Code CLI, headless (`claude -p`) |
| PDF text + coordinates | `pdfplumber` |
| OCR (scanned pages) | `pytesseract` + `pdf2image` (requires Tesseract + Poppler installed) |
| SQL safety parsing | `sqlglot` |
| Reports | `openpyxl` (xlsx), `python-docx` (docx), `reportlab` (pdf) |
| Scheduling | `APScheduler` (in the API process) |
| Frontend | React 18 + Vite + TypeScript + Tailwind CSS |
| Frontend data | TanStack Query; live updates via **Server-Sent Events** |
| PDF viewer | `react-pdf` (pdf.js) with a highlight overlay for bounding boxes |
| Tables in UI | TanStack Table |
| Tests | `pytest`, `pytest-asyncio`; frontend `vitest` (light) |
| Lint/format | `ruff`, `mypy` (strict on `core/` and `mcp_servers/`), `eslint` + `prettier` |

---

## 3. Architecture

```
┌──────────────────────────── Browser: http://localhost:5173 ────────────────────────────┐
│  Inbox · Data · Review · Ask · Reports · [Issue Log side panel]                         │
└───────────────▲───────────────────────────────────────────────┬─────────────────────────┘
                │ REST + SSE                                     │ uploads
┌───────────────┴───────────────────────────────────────────────▼─────────────────────────┐
│ FastAPI (api/)  — REST, SSE stream, APScheduler for scheduled reports                    │
└───────────────▲───────────────────────────────────────────────┬─────────────────────────┘
                │ reads/writes                                   │ inserts jobs
┌───────────────┴──────────────┐                 ┌───────────────▼─────────────────────────┐
│ PostgreSQL 16 (Docker)       │◄────────────────┤ Worker (worker/) — runs ON THE HOST     │
│  roles: papertrail_app (rw)  │   jobs table    │  polls jobs, runs pipeline stages,      │
│         papertrail_reader(ro)│                 │  shells out to `claude -p`              │
└───────────────▲──────────────┘                 └───────────────┬─────────────────────────┘
                │                                                │ spawns per stage
                │                                ┌───────────────▼─────────────────────────┐
                │                                │ claude -p  (headless Claude Code)        │
                │                                │  --mcp-config runtime/mcp-servers.json   │
                │                                └───────┬──────────────┬──────────────┬────┘
                │                          stdio         │              │              │
                │                       ┌────────────────▼──┐ ┌─────────▼────────┐ ┌───▼───────────────┐
                └───────────────────────┤ papertrail-db     │ │ papertrail-docs  │ │ papertrail-reports│
                                        │ typed writes,     │ │ parse, OCR, page │ │ xlsx/docx/pdf     │
                                        │ read-only query   │ │ text + word boxes│ │ from SQL results  │
                                        └───────────────────┘ └──────────────────┘ └───────────────────┘
```

**Key rule:** the agent never touches the database or filesystem directly. Everything goes through the MCP tools, and every tool validates its inputs with Pydantic.

**Where things run:**
- Docker: `postgres` only (plus an optional `adminer` for debugging).
- Host: API, worker, frontend dev server. The worker runs on the host because `claude -p` uses the host's Claude Code login.
- `make dev` (or `just dev`) starts everything: `docker compose up -d postgres`, the API, the worker and the frontend (use `honcho`/`Procfile`).

---

## 4. Repository layout

```
papertrail/
├── README.md                    # pitch, GIF, setup, architecture diagram, results
├── SPEC.md                      # this file
├── DECISIONS.md                 # decisions made during build
├── docker-compose.yml           # postgres (+ adminer)
├── Procfile                     # api, worker, web
├── Makefile                     # dev, test, migrate, seed, eval, lint
├── .env.example
├── pyproject.toml               # uv workspace
├── core/                        # shared Python package
│   ├── config.py                # pydantic-settings, reads .env
│   ├── db.py                    # engine/session factories (rw + ro)
│   ├── models.py                # SQLAlchemy models (§5)
│   ├── schemas.py               # Pydantic DTOs shared by API + MCP
│   ├── validation.py            # deterministic validators (§8)
│   ├── provenance.py            # quote → bbox matching
│   └── issues.py                # log_issue() helper
├── migrations/                  # Alembic
├── mcp_servers/
│   ├── docs_server.py           # papertrail-docs
│   ├── db_server.py             # papertrail-db
│   └── reports_server.py        # papertrail-reports
├── worker/
│   ├── main.py                  # job loop
│   ├── runtime.py               # AgentRuntime interface + ClaudeCodeRuntime
│   ├── pipeline.py              # stage orchestration
│   └── inbox_watcher.py         # watchdog on ./inbox
├── runtime/                     # isolated working dir for `claude -p` (see §7)
│   ├── mcp-servers.json
│   ├── prompts/
│   │   ├── intake.md
│   │   ├── extract.md
│   │   ├── validate.md
│   │   └── ask.md
│   └── schemas/                 # JSON Schemas for --json-schema per stage
├── api/
│   ├── main.py
│   ├── routes/ (documents.py, data.py, review.py, ask.py, reports.py, issues.py, events.py)
│   └── scheduler.py
├── web/                         # React app
├── eval/
│   ├── generate_synthetic.py    # fake invoices/receipts/POs + ground-truth JSON
│   ├── run_eval.py              # field-level accuracy report
│   └── data/                    # generated (gitignored except a small sample)
├── storage/                     # uploaded originals, page images, generated reports (gitignored)
├── inbox/                       # watched folder (gitignored)
└── tests/
```

---

## 5. Database schema

All tables have `id BIGSERIAL PK`, `created_at TIMESTAMPTZ DEFAULT now()`, and `updated_at` where rows change. Use `NUMERIC(14,2)` for money and keep a `currency CHAR(3)` (default `INR`). Add the indexes listed.

### 5.1 Pipeline / system tables

**documents**
| column | type | notes |
|---|---|---|
| original_filename | text | |
| storage_path | text | path under `storage/originals/` |
| sha256 | char(64) UNIQUE | dedupe: same file uploaded twice → reuse existing row |
| mime_type | text | pdf / png / jpeg only |
| page_count | int | |
| doc_type | text NULL | `invoice` \| `receipt` \| `purchase_order` \| `contract` \| `unknown` |
| doc_type_confidence | numeric(4,3) NULL | |
| status | text | `queued` → `parsing` → `classifying` → `extracting` → `validating` → `stored` \| `needs_review` \| `failed` |
| source | text | `upload` \| `inbox` |
| error | text NULL | last error summary |

**pages**: `document_id FK`, `page_number`, `has_text_layer bool`, `ocr_used bool`, `text text`, `words jsonb` (list of `{text, x0, y0, x1, y1}` in PDF points), `width`, `height`, `image_path`. Unique `(document_id, page_number)`.

**jobs**: `document_id FK NULL`, `kind` (`process_document` \| `generate_report`), `payload jsonb`, `status` (`pending`/`running`/`done`/`failed`/`retry_wait`), `attempts int`, `max_attempts int default 3`, `run_after timestamptz`, `locked_at`, `last_error`. Index `(status, run_after)`.

**extraction_runs**: `document_id FK`, `stage` (`intake`/`extract`/`validate`), `runtime` (`claude_code`), `model text NULL`, `started_at`, `finished_at`, `duration_ms`, `cost_usd numeric NULL` (from `total_cost_usd` in Claude Code JSON output), `session_id text`, `exit_code int`, `status`, `raw_output jsonb`.

**field_provenance**: one row per stored field value.
| column | notes |
|---|---|
| extraction_run_id FK | |
| document_id FK | |
| table_name | e.g. `invoices` |
| row_id | bigint |
| column_name | e.g. `total_amount` |
| value_text | normalized value as text |
| source_quote | exact text the agent quoted from the page |
| page_number | |
| bbox | jsonb `{x0,y0,x1,y1}` NULL; **computed by the server**, never by the model (§8.3) |
| confidence | numeric(4,3) |
Index `(table_name, row_id)`.

**review_queue**: `document_id FK`, `table_name`, `row_id NULL`, `column_name NULL`, `reason` (`low_confidence` \| `validation_failed` \| `unmatched_quote` \| `possible_duplicate` \| `unknown_doc_type`), `details jsonb`, `proposed_value text`, `status` (`open`/`approved`/`corrected`/`rejected`), `resolved_value text NULL`, `resolved_at`.

**issue_log**: required in every part of the app.
| column | notes |
|---|---|
| severity | `info` \| `warning` \| `error` |
| component | `worker` \| `mcp-docs` \| `mcp-db` \| `mcp-reports` \| `api` \| `scheduler` \| `runtime` \| `web` |
| document_id FK NULL | |
| job_id FK NULL | |
| code | short machine code, e.g. `CLAUDE_EXIT_NONZERO`, `RATE_LIMITED`, `OCR_FAILED`, `TOTAL_MISMATCH`, `SQL_REJECTED` |
| message | human-readable |
| details | jsonb (stderr tail, stack trace, offending payload) |
| resolved | bool default false |

**reports**: `kind` (`xlsx`/`docx`/`pdf`), `template` (§9.3), `params jsonb`, `file_path`, `status`, `error`.

**report_schedules**: `template`, `kind`, `params jsonb`, `cron text`, `enabled bool`, `last_run_at`.

### 5.2 Business tables

**vendors**: `name`, `normalized_name` (lowercase, stripped of punctuation and suffixes like "pvt ltd", "llc", "inc"), `gstin text NULL`, `tax_id text NULL`, `email`, `phone`, `address`. Unique index on `normalized_name`. Also store `aliases text[]`.

**invoices**: `document_id FK`, `vendor_id FK`, `invoice_number`, `invoice_date date`, `due_date date NULL`, `currency`, `subtotal`, `tax_amount`, `total_amount`, `po_number text NULL`, `bill_to text NULL`. Unique `(vendor_id, invoice_number)` → a violation means a possible duplicate, which goes to review.

**invoice_line_items**: `invoice_id FK ON DELETE CASCADE`, `line_no`, `description`, `quantity numeric(12,3)`, `unit_price`, `amount`, `tax_rate numeric(5,2) NULL`.

**receipts**: `document_id FK`, `vendor_id FK`, `receipt_date`, `currency`, `total_amount`, `payment_method text NULL`.

**purchase_orders**: `document_id FK`, `vendor_id FK`, `po_number`, `po_date`, `currency`, `total_amount`. Unique `(vendor_id, po_number)`.
**purchase_order_items**: same shape as invoice line items.

**contracts**: `document_id FK`, `title`, `effective_date`, `end_date NULL`, `renewal_terms text NULL`, `contract_value NULL`, `currency NULL`, `governing_law text NULL`.
**contract_parties**: `contract_id FK`, `party_name`, `role` (`client`/`vendor`/`other`), `vendor_id FK NULL`.

### 5.3 Database roles
- `papertrail_app`: read/write, used by API, worker and the db MCP server's write tools.
- `papertrail_reader`: `SELECT` only on business tables + `documents`, with `default_transaction_read_only = on` and `statement_timeout = '5s'`. Used **only** by `query_database` and the Ask feature.
- Create both roles in an init SQL script mounted into the Postgres container, and/or in an Alembic migration.

---

## 6. MCP servers

All three are stdio servers built with `FastMCP`. Every tool:
- has a precise docstring (this is what the model reads),
- validates inputs with Pydantic models from `core/schemas.py`,
- returns structured JSON (no free-form prose),
- on error returns `{ "ok": false, "error_code": "...", "message": "..." }` **and** writes an `issue_log` row,
- has a unit test.

### 6.1 `papertrail-docs` (`mcp_servers/docs_server.py`)

| tool | input | output | notes |
|---|---|---|---|
| `get_document_info` | `document_id` | filename, mime, page_count, status, doc_type | |
| `parse_document` | `document_id` | per page: `has_text_layer`, `ocr_used`, char count | Runs pdfplumber; if a page has < 20 chars, render it at 300 DPI and OCR it. Stores into `pages`. Idempotent. |
| `get_page_text` | `document_id`, `page_number` | page text with line numbers | Text only, no coordinates (keeps the model's context small). |
| `search_document` | `document_id`, `query` | matches `[{page, line, snippet}]` | Case-insensitive substring search. |
| `set_document_type` | `document_id`, `doc_type`, `confidence`, `reasoning` | ok | Used by the Intake agent. |

### 6.2 `papertrail-db` (`mcp_servers/db_server.py`)

**Write tools (typed, `papertrail_app` role).** Every write tool takes a `fields` object where each field is `{ value, source_quote, page_number, confidence }`. The server:
1. validates types (dates, decimals, currency codes),
2. computes the bbox from `source_quote` via `core/provenance.py`,
3. writes the business row **and** the `field_provenance` rows in **one transaction**,
4. sends any field with confidence < `REVIEW_CONFIDENCE_THRESHOLD` (default 0.85), or whose quote didn't match the page, to `review_queue`,
5. returns the new row IDs.

| tool | notes |
|---|---|
| `find_vendor` | `name`, optional `gstin` → best matches with similarity score (use `pg_trgm`) |
| `upsert_vendor` | Match by GSTIN/tax ID first, then `normalized_name`; otherwise create. Returns `vendor_id`, `created: bool`. |
| `create_invoice` | Header fields + `vendor_id`. Duplicate `(vendor_id, invoice_number)` → do not insert; return `error_code: DUPLICATE` and add a `possible_duplicate` review item. |
| `add_invoice_line_items` | `invoice_id`, list of line items (each field with provenance). |
| `create_receipt` | |
| `create_purchase_order` / `add_purchase_order_items` | |
| `create_contract` / `add_contract_parties` | |
| `flag_for_review` | `document_id`, `reason`, `details`, optional `table_name/row_id/column_name/proposed_value` |
| `mark_document_status` | `document_id`, `status` (`stored` / `needs_review` / `failed`), `note` |

**Read tools (`papertrail_reader` role).**

| tool | notes |
|---|---|
| `get_schema` | Returns business tables, columns, types, FKs and a one-line description per table. Generate it from SQLAlchemy metadata plus a descriptions dict. |
| `get_record` | `table_name`, `row_id` → row + its provenance. Validate `table_name` against an allowlist. |
| `query_database` | `sql`. Parse with `sqlglot`; **reject anything that isn't a single `SELECT`** (no CTEs that write, no `;` chaining, no functions like `pg_sleep`, `pg_read_file`, `dblink`). Wrap it as `SELECT * FROM (<sql>) q LIMIT 500`. Runs with the reader role and a 5s timeout. Returns `{columns, rows, row_count, truncated}`. A rejected query is logged as `SQL_REJECTED`. |

### 6.3 `papertrail-reports` (`mcp_servers/reports_server.py`)

| tool | notes |
|---|---|
| `list_report_templates` | Returns the templates in §9.3 with their params. |
| `generate_report` | `template`, `kind` (xlsx/docx/pdf), `params` → runs the template's **predefined SQL** (read-only), renders the file into `storage/reports/`, inserts a `reports` row, returns `report_id` + path. |
| `generate_custom_table_report` | `title`, `sql` (goes through the same safety checks as `query_database`), `kind` → simple tabular report. Used by Ask → "Export this". |

---

## 7. Agent runtime: headless Claude Code

### 7.1 Isolation
- `claude -p` runs with `cwd=runtime/`. That folder contains **only** `mcp-servers.json`, `prompts/` and `schemas/`. No `.claude/settings.json` hooks, no `.mcp.json`, no `CLAUDE.md` from the main repo should leak in.
- Don't use `--bare`, because bare mode ignores the subscription login and requires `ANTHROPIC_API_KEY`.
- `runtime/mcp-servers.json` launches the three servers with absolute paths via `uv run --directory <repo> python -m mcp_servers.<name>`, passing `DATABASE_URL`, `DATABASE_URL_READONLY` and `STORAGE_DIR` as env vars. **Generate this file at startup** from `.env` (template it) so paths are always correct.

### 7.2 Invocation (`worker/runtime.py`)

```python
class AgentRuntime(Protocol):
    def run_stage(self, stage: str, prompt: str, schema_path: Path,
                  allowed_tools: list[str], timeout_s: int) -> StageResult: ...

class ClaudeCodeRuntime:
    # Builds and runs:
    # claude -p "<prompt>"
    #   --mcp-config runtime/mcp-servers.json
    #   --append-system-prompt-file runtime/prompts/<stage>.md
    #   --allowedTools "<comma-separated tools for this stage>"
    #   --permission-prompts none
    #   --output-format json
    #   --json-schema "<contents of runtime/schemas/<stage>.json>"
    #   [--model $CLAUDE_MODEL]  (only if set)
```

- Parse stdout as JSON. Success = exit code 0 **and** a `structured_output` field present. Record `session_id`, `total_cost_usd`, duration and exit code in `extraction_runs`.
- **Failure handling** (each one also creates an `issue_log` row with the stderr tail and stdout `result`):
  - `claude` not found → `CLAUDE_NOT_INSTALLED`, fail the job, show a banner in the UI.
  - Not logged in / auth error → `CLAUDE_AUTH`, pause the queue, show a banner: "Run `claude` once in a terminal and sign in."
  - Rate or usage limit (detect `rate_limit` / usage-limit text in the output) → `RATE_LIMITED`, set the job to `retry_wait` with exponential backoff (2m, 8m, 30m), **don't** count it as a failed attempt.
  - Timeout (default 600s) → `CLAUDE_TIMEOUT`, retry.
  - Missing `structured_output` → `NO_STRUCTURED_OUTPUT`, retry once, then mark the document `needs_review`.
- On startup the worker runs a **health check** (`claude --version`, plus a tiny `claude -p "reply OK" --output-format json`) and shows the result on a status chip in the UI header.
- Stretch: add `ApiRuntime` behind the same interface (uses `ANTHROPIC_API_KEY`), selected by `AGENT_RUNTIME=claude_code|api`. Not required for v1.

### 7.3 Per-stage tool allowlists (least privilege)

| stage | allowed tools |
|---|---|
| intake | `mcp__papertrail-docs__get_document_info`, `…__parse_document`, `…__get_page_text`, `…__set_document_type` |
| extract | docs: `get_page_text`, `search_document`; db: `find_vendor`, `upsert_vendor`, `create_invoice`, `add_invoice_line_items`, `create_receipt`, `create_purchase_order`, `add_purchase_order_items`, `create_contract`, `add_contract_parties`, `flag_for_review` |
| validate | db: `get_record`, `query_database`, `flag_for_review`, `mark_document_status`; docs: `get_page_text`, `search_document` |
| ask | db: `get_schema`, `query_database` only |

No built-in Claude Code tools (Bash, Read, Edit, Write, WebFetch) are allowed in any stage.

---

## 8. Pipeline

### 8.1 Flow per document
1. **Upload / inbox:** API (or watcher) stores the file at `storage/originals/<sha256>.<ext>`, dedupes on sha256, creates a `documents` row (`queued`) and a `process_document` job.
2. **Worker** claims the job (`FOR UPDATE SKIP LOCKED`). Concurrency is set by `WORKER_CONCURRENCY` (default 2).
3. **Intake stage:** the agent parses, reads the first pages and sets `doc_type`. Output schema: `{doc_type, confidence, page_ranges?, notes}`. If `unknown` or confidence < 0.6 → review item `unknown_doc_type`, status `needs_review`, stop.
4. **Extract stage:** the agent reads the pages and calls the typed write tools with a quote and confidence for every field. Output schema: `{records_created: [{table, row_id}], fields_flagged: int, notes}`.
5. **Deterministic validation (Python, not LLM):** `core/validation.py` runs on the created rows (§8.2). Failures become review items + `issue_log` warnings.
6. **Validate stage (LLM):** only runs if step 5 found problems **or** `ALWAYS_LLM_VALIDATE=true`. The agent re-reads the relevant page text to confirm or explain the issue, then flags or confirms. Output schema: `{confirmed: [...], flagged: [...], final_status}`.
7. **Finalize:** status = `stored` if there are no open review items for the document, else `needs_review`. Emit an SSE event at every status change.

### 8.2 Deterministic validators (`core/validation.py`)
- Line items: `sum(amount) == subtotal` (tolerance ±1.00 or 0.5%).
- `subtotal + tax_amount == total_amount` (same tolerance).
- Each line: `quantity × unit_price ≈ amount`.
- Dates parse, `invoice_date` isn't in the future (+7 days of grace), `due_date >= invoice_date`.
- Currency is a valid ISO 4217 code.
- GSTIN format (if present): `^\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$`.
- Duplicate check: same vendor + invoice number, **or** same vendor + same total + date within 3 days → `possible_duplicate`.
- Every validator returns `ValidationResult(code, passed, message, details)` and has unit tests.

### 8.3 Provenance matching (`core/provenance.py`)
- The model **never outputs coordinates**. It outputs `source_quote` + `page_number`.
- The server normalizes whitespace and case, then finds the quote in that page's `words` (exact token-sequence match, then fuzzy with `rapidfuzz`, ratio ≥ 90). The bbox is the union of the matched words' boxes.
- No match → store provenance with `bbox = NULL`, add an `unmatched_quote` review item and log an `info` issue.

---

## 9. Backend API (FastAPI)

### 9.1 Endpoints
```
GET    /api/health                      → db ok, worker heartbeat, claude status
POST   /api/documents                   → multipart upload (multiple files); 25 MB max each; pdf/png/jpg only
GET    /api/documents?status=&type=     → list with paging
GET    /api/documents/{id}              → detail + pages + extraction_runs + review items
GET    /api/documents/{id}/file         → original file (for the viewer)
POST   /api/documents/{id}/reprocess    → new job
DELETE /api/documents/{id}              → deletes doc + its business rows (cascade) + file

GET    /api/tables                      → business tables + row counts
GET    /api/tables/{name}?page=&sort=&filter=   → rows (allowlisted table names)
GET    /api/records/{table}/{id}        → row + provenance (bbox, page, quote, confidence)

GET    /api/review?status=open          → review items with context
POST   /api/review/{id}/approve
POST   /api/review/{id}/correct         → {value}; updates the business row + provenance (confidence=1.0, source='human')
POST   /api/review/{id}/reject

POST   /api/ask                         → {question} → {sql, columns, rows, explanation}  (runs ask stage)
POST   /api/ask/export                  → {sql, kind, title} → report

GET    /api/reports/templates
POST   /api/reports                     → {template, kind, params} → job
GET    /api/reports                     → list
GET    /api/reports/{id}/download
GET/POST/PATCH/DELETE /api/report-schedules

GET    /api/issues?severity=&component=&resolved=
PATCH  /api/issues/{id}                 → {resolved}
GET    /api/issues/export               → CSV, so issues can be reported back

GET    /api/events                      → SSE: document.status, job.update, issue.created, report.ready
```

### 9.2 Live updates
Workers publish events with Postgres `LISTEN/NOTIFY` (channel `papertrail_events`). The API listens and fans out to SSE clients.

### 9.3 Report templates (predefined SQL in `mcp_servers/reports_templates.py`)
| template | params | content |
|---|---|---|
| `invoice_register` | date_from, date_to | every invoice with vendor, number, dates, totals; Excel has autofilter + frozen header + a totals row with formulas |
| `vendor_spend` | date_from, date_to | spend per vendor, invoice count, avg invoice; Excel includes a bar chart; Word/PDF include a summary paragraph + table |
| `duplicates_and_exceptions` | — | possible duplicates, validation failures, open review items |
| `monthly_summary` | month | KPIs (docs processed, total spend, top 5 vendors, review rate) as a 1–2 page Word/PDF |
| `contracts_expiring` | within_days | contracts ending soon |

Every report has a header (title, date range, generated-at) and a footer saying "Generated by PaperTrail".

---

## 10. Frontend (React)

Clean, modern, light/dark. Left nav + top bar with a **Claude status chip** (green "Claude Code ready" / amber "Rate limited – retrying at 14:32" / red "Not logged in").

1. **Inbox:** drag-and-drop zone (multiple files), and a live table of documents with a status pill moving through the stages, doc type, timing and cost. Clicking a row opens the document detail drawer: run timeline per stage, extracted records, review items, and a "Reprocess" button.
2. **Data:** table picker (vendors, invoices, line items, receipts, POs, contracts) → sortable, filterable grid. **Clicking a cell** opens a split view: PDF on the right, scrolled to the page with the bbox **highlighted**, showing the source quote and confidence underneath. Low-confidence cells get a subtle amber underline.
3. **Review:** queue of open items. Each card shows the reason, the proposed value, the highlighted PDF snippet and buttons (Approve / Correct with inline edit / Reject). Keyboard shortcuts: `a`, `c`, `r`, `j`/`k`.
4. **Ask:** question box with example chips ("Top 5 vendors by spend this quarter", "Invoices over ₹1,00,000 without a PO number"). Shows the generated SQL (collapsible, syntax-highlighted), a results table and an "Export as Excel / Word / PDF" button.
5. **Reports:** template cards → param form → kind → Generate. A list of generated reports with download links. A schedules tab.
6. **Issue Log (side panel, reachable from every page):** a toggle button with an unresolved-count badge. Lists issues newest first, with filters (severity, component), expandable details (stderr tail, payload), "Mark resolved", "Copy as text" and "Export CSV". Frontend runtime errors (error boundary + `window.onerror`) are also POSTed here with component `web`.

Empty states, loading skeletons and toasts for SSE events. No page should crash on an empty database.

---

## 11. Configuration (`.env.example`)

```
DATABASE_URL=postgresql+psycopg://papertrail_app:papertrail@localhost:5432/papertrail
DATABASE_URL_READONLY=postgresql+psycopg://papertrail_reader:reader@localhost:5432/papertrail
STORAGE_DIR=./storage
INBOX_DIR=./inbox
AGENT_RUNTIME=claude_code
CLAUDE_BIN=claude
CLAUDE_MODEL=                 # optional; empty = Claude Code default
CLAUDE_TIMEOUT_S=600
WORKER_CONCURRENCY=2
REVIEW_CONFIDENCE_THRESHOLD=0.85
ALWAYS_LLM_VALIDATE=false
DEFAULT_CURRENCY=INR
MAX_UPLOAD_MB=25
```

---

## 12. Evaluation harness (this produces the accuracy number for the README)

- `eval/generate_synthetic.py`: uses `reportlab` + `Faker` (locale `en_IN`) to generate **N** documents (default 200: 120 invoices, 40 receipts, 25 POs, 15 contracts) with **ground-truth JSON** for each. Vary the layouts (at least 5 invoice templates: different column orders, header positions, tables with and without borders, multi-page line items, GST breakdowns). Render ~20% as **scanned-looking images** (rasterize, slight rotation, noise) to exercise OCR. Include ~5 deliberate duplicates and ~5 documents whose totals don't add up.
- `eval/run_eval.py`: loads the docs into a **separate database** (`papertrail_eval`), runs the full pipeline, compares the stored values with ground truth (numbers: exact after rounding to 2 dp; dates: exact; strings: normalized, with fuzzy ratio ≥ 95 as a match), and outputs:
  - field-level accuracy overall and per doc type and per field,
  - doc type classification accuracy,
  - duplicate/exception detection recall,
  - review rate (% of fields sent to review),
  - average seconds and cost per document,
  - `eval/results/<timestamp>.json` + a markdown summary that is pasted into the README.
- `make eval N=50` runs a smaller set.

---

## 13. Quality requirements

- **Tests:** unit tests for every MCP tool (with a test DB via `pytest` fixtures + transactions rolled back), the validators, provenance matching, SQL safety (include an attack list: `DELETE`, `UPDATE`, `DROP`, `; DROP`, `pg_sleep`, `COPY`, `INSERT … SELECT`, write-CTEs) and the job queue. Integration test: run the pipeline on 3 sample docs with `ClaudeCodeRuntime` replaced by a `FakeRuntime` that calls the MCP tool functions directly with scripted outputs, so CI doesn't need Claude.
- **Logging:** `structlog` JSON logs; every log line carries `document_id`/`job_id` where relevant.
- **Errors never vanish silently:** every `except` either re-raises or calls `log_issue()`.
- **Type checking:** `mypy --strict` passes on `core/` and `mcp_servers/`.
- `make lint test` passes before each phase is called done.

---

## 14. Build phases and acceptance criteria

**Phase 0: Scaffold**
- uv workspace, docker-compose (Postgres 16 with `pg_trgm`), Alembic, Makefile, Procfile, `.env.example`, React app with Tailwind and the nav shell.
- ✅ `make dev` starts Postgres, the API (`/api/health` ok), the worker (heartbeat) and the web app (empty pages render).

**Phase 1: Database + docs MCP**
- All models + migrations + roles. `papertrail-docs` server with OCR fallback. Issue log table and the `log_issue()` helper.
- ✅ `parse_document` works on a text PDF and on a scanned PNG; pages store words with coordinates; tests pass.

**Phase 2: DB MCP + provenance + validators**
- All write and read tools, SQL safety, provenance matching, deterministic validators.
- ✅ The SQL-attack test list is rejected 100%; a scripted `create_invoice` call writes the invoice + line items + provenance with bboxes in one transaction.

**Phase 3: Worker + headless Claude Code pipeline**
- Job queue, `ClaudeCodeRuntime`, the generated `mcp-servers.json`, stage prompts + JSON Schemas, inbox watcher, retry/backoff, health check, `FakeRuntime` integration test.
- ✅ Dropping 3 sample invoices into `inbox/` produces `stored` documents with correct rows; killing the login or simulating a rate limit produces the right issue codes and retries.

**Phase 4: API + core UI**
- Endpoints, SSE, Inbox page, Data page with the PDF highlight viewer, Review page, Issue Log panel.
- ✅ Upload in the browser → watch the status change live → click a value → the PDF opens on the right page with the highlight. Correcting a review item updates the row.

**Phase 5: Ask + Reports**
- Ask stage, Ask page, report templates (xlsx/docx/pdf), schedules.
- ✅ "Top 5 vendors by spend" returns correct results; all 5 templates generate valid files that open without errors in Excel/Word/a PDF viewer (verify by reopening the files with openpyxl / python-docx / pypdf in tests).

**Phase 6: Eval + polish**
- Synthetic generator, eval runner, README with the architecture diagram, a GIF placeholder, setup steps and the results table filled in from a real eval run. Seed command `make seed` loads 20 demo docs.
- ✅ `make eval N=50` completes and writes results; README numbers come from the actual results file (never invented).

**Stretch (only after Phase 6):** `ApiRuntime` (API key fallback), a Schema Architect agent that proposes Alembic migrations for new document types (stored in a `schema_proposals` table and applied only after the user approves in the UI), and a one-click "Export all data" (multi-sheet Excel).

---

## 15. README must include
1. Title + one-line pitch + demo GIF.
2. "How it works" diagram (the agent pipeline + the 3 MCP servers).
3. Why it's built this way: least-privilege tools per stage, read-only SQL role, server-computed provenance, deterministic validators before LLM validation.
4. Setup: prerequisites (Docker, Python 3.12, uv, Node 20, Tesseract, Poppler, **Claude Code installed and logged in once**), then `cp .env.example .env && make dev`.
5. Results table from the eval run.
6. Using the MCP servers directly in Claude Desktop / Claude Code (a sample config snippet).
7. Known limitations.
