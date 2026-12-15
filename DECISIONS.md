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

- **Document dates are nullable** (`invoice_date`, `receipt_date`, `po_date`, `effective_date`; migration 0003). When OCR makes a date unreadable, the record is still stored, and a `MISSING_VALUE` check asks a person for the date. Before, the whole record was dropped, and the duplicate check with it. The first evaluation pilot found this.
- **`invoices.subtotal` and `tax_amount` are nullable.** Some invoices print only a total, and a required column would push the agent to invent a number.
- **`field_provenance.source`** (`agent` / `human`) added; the review API (§9.1) needs it.
- **`field_provenance.extraction_run_id` is nullable**, because the MCP servers can also be used directly from Claude Desktop, outside a pipeline run.
- **`jobs.rate_limit_hits`** added. Rate limits back off on their own schedule without using up attempts.
- **Deleting or reprocessing a document keeps vendors that anything else refers to** and removes those known only through that document.

## MCP servers

- **Servers enforce scope, not just the prompt.** Each run passes its document ID and tool list to the servers. Tools refuse any other document (`OUT_OF_SCOPE`) and any other tool (`TOOL_NOT_ALLOWED`). Documents are untrusted: text planted in one must not be able to change another.
- **A quote must contain its value.** Beyond §8.3, a field also goes to review when the quoted text is on the page but does not contain the number, date or identifier that was extracted. Sums of two or three quoted numbers pass, because `tax_amount` is often CGST + SGST. So does twice a quoted number when the quote names CGST or SGST, which are equal by law.
- **Fuzzy quote matching never accepts a different digit.** One wrong digit in a long quote still scores above 90.
- **`query_database` allows functions by list** instead of blocking known bad ones, and only over the readable tables.
- **`get_record` uses the read/write role**, because it returns provenance, which the reader role cannot see. Its query is fixed, by primary key.

## Pipeline

- **The worker parses a document before the intake agent starts.** A damaged file fails without using tokens, and OCR does not eat into the agent's time limit. The agent's own `parse_document` call then returns at once.
- **Extraction tools are narrowed by document type**: a receipt run cannot create invoices.
- **The validation agent explains problems but never closes them**, and has no `mark_document_status`, although §7.3 lists it. The worker derives the final status from the open review items. Otherwise a document could contain text that talks the agent into approving it.
- **A stage that produced nothing gets one more try**: extraction that stores and flags nothing, or classification that comes back unclear. In the evaluation, an agent found no tools because the docs MCP server was still starting on a busy machine, and gave up. The docs server also loads its PDF libraries only when first needed, to start faster.
- **A rate limit pauses all agent jobs**, not only the one that hit it, until the waiting time is over.
- **After a lost login the queue resumes by itself.** The worker asks `claude auth status` every 30 seconds, which makes no model call.
- **MCP servers are started with the worker's own Python**, not through `uv run`: faster, and independent of PATH.
- **Processed inbox files move to `inbox/processed/`**, unusable ones to `inbox/rejected/`.
- **Receipts count as duplicates only on the same day.** They have no number, and buying the same thing on consecutive days is normal.

## API and UI

- **Review decisions by item type.** Approve keeps the value or record. Correct stores a person's value with confidence 1.0 and `source = human`, keeping the quote and box. Reject clears an optional value; a required one has to be corrected instead. Rejecting a possible duplicate discards that record with its lines. For an unclear document type, "correct" picks the type and processes the file again.
- **A failed check can be fixed through any value it compares.** For `6 × 500 ≠ 2,500` the wrong value may be the quantity, not the amount the item points at. If the check still fails after a correction, the item stays open with the new message.
- **Corrections re-run the checks**, and failed-check items that now pass close by themselves.
- **No CSRF tokens; an Origin check instead.** Writes from another site's page are refused, and Host must be `localhost` or `127.0.0.1`, which stops DNS rebinding.
- **Uploaded files are served with `Content-Security-Policy: sandbox`** and `nosniff`, so an uploaded file can never act as a page of the app.
- **Page previews are JPEG.** PNG with noisy scans was 3 seconds per page on this machine; JPEG is instant.
- **Cells the agent was unsure about** (below the review threshold, or quote not found) get an amber underline in the Data grid until a person corrects them.

## Reports and Ask

- **Report SQL runs on the read/write role in a `READ ONLY` transaction**, not as `papertrail_reader`. The exceptions and monthly reports need the review queue and provenance, which the reader role must not see. The SQL is fixed in code, never written by a model.
- **Date ranges accept a relative `period`** (`last_month`, `this_quarter` and so on). A schedule with fixed dates would produce the same report forever.
- **Amounts in different currencies are never added up.** Reports total per currency; Excel uses one `SUMIFS` row per currency.
- **Text from documents never becomes markup or formulas**: Excel cells are typed as text, PDF text is escaped, CSV cells starting with `= + - @` get an apostrophe.
- **PDF reports use Arial or DejaVu Sans when available.** The built-in PDF fonts have no rupee sign.
- **The monthly summary is Word or PDF only**, as SPEC §9.3 describes it.
- **Cron weekday numbers mean what standard cron means** (0 = Sunday). APScheduler counts from Monday, so numbers are translated to names first.
- **Ask shows rows from the database, not from the model.** The agent returns only its final SQL, which is checked and run again.

## Evaluation

- **At least 3 duplicates and 3 bad totals**, even for small runs. At N = 50, SPEC's 2.5% would be one of each, and a recall of 0% or 100% says little.
- **Planted bad totals are 2–6% off.** §8.2 tolerates 1.00 or 0.5% of the total, whichever is larger. The pilot planted errors of 0.3%, which by that rule add up.
- **Duplicates differ from their original as files** (another layout, or a scan), so the SHA-256 check at upload does not catch them and the content checks have to.
- **Duplicate documents are not scored for fields**: correctly handled, nothing new is stored for them.
- **Agents in the evaluation use Sonnet by default** (`--model`). Claude Code's default model on the plan used here costs several times more per document.

## After the build

- **"Export all data" covers the business tables and `documents`**, a sheet each, with the same text-never-becomes-a-formula rule as the reports. Review items, provenance and the issue log are left out: they are views of the pipeline, not the data.
- **The cost column is labelled "Est. API cost"**, with a tooltip. On a subscription the figure is not a charge.
- **Line items may add up to the total instead of the subtotal.** Many real invoices print each line with its tax included. The line-item check passes when the lines match either. Found on real invoices, where it raised 15 false alarms.
- **A quote that starts or ends with a symbol has a word edge there**, so `₹` is found in `₹100.00`. Digits stay joined: `250` is still not found in `1,250.00`. Found on real invoices that print the sign against the number. As a fallback, a currency quote that is not on the page is looked for in the usual printed forms (for INR: `₹`, `Rs.`, `Rs`, `INR`, `Rupees`), and the form found is stored as the quote.
- **Duplicates are also found through page text.** A document that stored nothing, typically a scan whose vendor could not be read, is compared with stored invoices by invoice number and total, in both directions. Both must appear, numbers shorter than 4 characters are ignored, and documents already known as duplicates are left out. On the evaluation set this flags exactly the one pair that was missed.
