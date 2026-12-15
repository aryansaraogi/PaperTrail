# PaperTrail

**Drop a folder of invoices. Agents turn them into a clean, queryable database, and every value links back to the exact spot on the PDF.**

<!-- Demo GIF goes here: docs/demo.gif (upload → live status → click a value → highlighted source) -->

![Click any value to see where it came from](docs/data-provenance.png)

PaperTrail is a local web app. You drop in PDFs or photos of invoices, receipts, purchase orders and contracts. A pipeline of Claude agents classifies each document, extracts its contents into PostgreSQL tables and checks the result. Values the agents are unsure about go to a review queue. You can ask questions in plain English and export Excel, Word or PDF reports.

The agents run on **headless Claude Code** (`claude -p`) with your existing Claude Code login. No API key is needed.

## How it works

```mermaid
flowchart LR
    U[Upload or inbox/ folder] --> Q[(jobs table)]
    Q --> W[Worker]
    W -->|parse + OCR| P[Pages: text + word boxes]
    W --> I[Intake agent<br/>classify]
    I --> E[Extract agent<br/>typed writes with quotes]
    E --> V{Deterministic<br/>checks}
    V -->|problems| L[Validate agent<br/>explains]
    V -->|clean| S[stored]
    L --> R[needs_review]

    subgraph MCP servers
      D[papertrail-docs<br/>parse, page text, search]
      B[papertrail-db<br/>typed writes, read-only SQL]
      RP[papertrail-reports<br/>xlsx / docx / pdf]
    end
    I -.-> D
    E -.-> D & B
    L -.-> D & B
```

1. **Intake.** The worker stores the file (deduplicated by SHA-256) and queues a job. It extracts each page's text and word positions with pdfplumber, falling back to Tesseract OCR for scans. The intake agent then decides the document type.
2. **Extract.** The extract agent reads the pages and calls typed tools such as `create_invoice`. Every field comes with the exact text it was read from (`source_quote`), the page and a confidence score.
3. **Check.** Plain Python checks the arithmetic (line items against the subtotal, subtotal plus tax against the total, quantity × price against the amount), dates, currency codes and GSTIN format, and looks for duplicates.
4. **Explain.** Only when a check fails does the validate agent re-read the page and say whether the document itself is wrong or the extraction is.
5. **Review.** Anything doubtful waits in the review queue. Each item shows the highlighted spot on the page, with approve, correct and reject actions and keyboard shortcuts.

Everything updates live in the browser through Server-Sent Events, fed by Postgres `LISTEN/NOTIFY`.

## Why it's built this way

- **Least privilege per stage.** Each agent run gets only the MCP tools its stage needs, and an extraction run gets only the tools for the document type it is working on. No built-in Claude Code tools (Bash, Read, Write, WebFetch) are available at all. The servers enforce this themselves: a tool outside the stage's list is refused, and so is any document other than the one the run is about. A document can contain text addressed to the agent, and that text must not be able to reach other documents.
- **Read-only SQL, three times over.** Model-written SQL is parsed with sqlglot and must be a single `SELECT` over business tables. Functions that sqlglot does not know, which includes `pg_sleep`, `pg_read_file` and `dblink`, are refused unless they are on an allowlist. It then runs as a `papertrail_reader` role that only has `SELECT` grants and read-only transactions, under a 5-second timeout. The test suite runs 60 attack queries against this.
- **The server computes provenance, not the model.** The model never outputs coordinates. It quotes text, and the server finds that text among the page's words and stores the bounding box. A quote that is not on the page, or that does not contain the extracted number or date, sends the field to review.
- **Deterministic checks before LLM checks.** Arithmetic and formats do not need a model's opinion. The validate agent runs only when a check fails, and it can explain a problem but never close one. Only a person closes review items.
- **Every failure is visible.** Every `except` either re-raises or writes to the issue log. The Issue Log panel shows parser errors, rejected SQL, rate limits and lost logins, with details and CSV export.

## Setup

Prerequisites:

- Docker
- Python 3.12 and [uv](https://docs.astral.sh/uv/)
- Node 20 or newer
- [Tesseract](https://github.com/UB-Mannheim/tesseract/wiki) and [Poppler](https://github.com/oschwartz10612/poppler-windows) (for OCR)
- `make`
- **Claude Code, installed and logged in once**: run `claude` in a terminal and sign in.

On Windows, all of these are available through winget: `astral-sh.uv`, `UB-Mannheim.TesseractOCR`, `oschwartz10612.Poppler` and `ezwinports.make`. If `claude` is not on your PATH, PaperTrail uses the copy bundled with the Claude Code VS Code extension.

```sh
cp .env.example .env
make install    # Python and Node dependencies
make dev        # Postgres, migrations, API, worker and web app
```

Open http://localhost:5173. The chip in the top bar shows whether Claude Code is ready. `make seed` drops 20 demo documents into `inbox/`. **Export all data to Excel**, on the Data page, downloads every table as a sheet of one workbook.

| Command | What it does |
|---|---|
| `make dev` | Starts everything: Postgres in Docker, then API (port 8010), worker and Vite (port 5173) via honcho |
| `make test` | pytest (no Claude needed; a `FakeRuntime` stands in) and vitest |
| `make lint` | ruff, mypy `--strict`, eslint, prettier, tsc |
| `make seed` | 20 demo documents into `inbox/` |
| `make eval N=50` | Accuracy run on N synthetic documents in a separate database |

Agents use Claude Code's default model unless `CLAUDE_MODEL` is set in `.env`. On a Pro plan, `CLAUDE_MODEL=sonnet` lets far more documents through before the usage limit. When the limit is reached, the queue pauses and retries after 2, 8 and then 30 minutes.

## Results

From `make eval N=50` on 15 December 2026: 50 synthetic documents (30 invoices in five layouts, 10 receipts, 6 purchase orders, 4 contracts), plus 3 planted duplicates, so 53 files. 12 of them were scans, and 6 had more than one page. The agents ran on `claude-sonnet-5-5`, two documents at a time. The full output, document by document, is in [eval/results/20261215-1417.json](eval/results/20261215-1417.json).

| Metric | Result |
|---|---|
| Field-level accuracy, all fields | 98.8% (1,755 of 1,776) |
| … invoices | 98.7% |
| … receipts | 100.0% |
| … purchase orders | 99.3% |
| … contracts | 100.0% |
| … digital PDFs | 99.9% |
| … scans (OCR) | 93.8% |
| Document type accuracy | 100.0% |
| Duplicate detection recall (3 planted) | 66.7% |
| Bad-total detection recall (3 planted) | 100.0% |
| Fields sent to review | 0.9% |
| Agent time per document | 39.1 s |
| Wall-clock time per document (2 in parallel) | 20.7 s |
| Cost per document (API list price) | $0.065 |

On a Claude Pro plan, the run used about 30% of one 5-hour usage window.

All 21 wrong fields come from scans, and all but one from two documents:

- **`invoice-008-scan.png` stored nothing** (18 fields). OCR turned the vendor's name into "a RS". The agent did not guess a name and sent the document to review instead. Its later digital copy then had nothing to be compared with, so it was stored as new: that is the missed duplicate. Since this run, a document that stored nothing is also compared by its page text: invoice number and total. On this run's data, that flags exactly this pair and nothing else.
- **A GSTIN misread on `invoice-029-scan.pdf`** (`07…9414I3ZN` became `O7…941413ZN`). The GSTIN check flagged it for review. The vendor is shared, and stored vendor details are never overwritten, so the same wrong GSTIN also counts against a later purchase order from that vendor until someone corrects it (2 fields).
- **One quantity misread** on another scan.

An earlier run on the same documents ([eval/results/20261215-1332.json](eval/results/20261215-1332.json)) scored 96.9%. There, one purchase order stored nothing: its agent looked for tools while the docs MCP server was still starting on the busy machine, and gave up. Since then, a stage that stores and flags nothing gets a second try, and the docs server starts faster. That retry did not trigger in the run above, because every server came up in time; a test covers it.

## Using the MCP servers directly

The three servers are ordinary stdio MCP servers, so Claude Desktop or Claude Code can use them outside the pipeline. Without the per-run variables (`PAPERTRAIL_DOCUMENT_ID`, `PAPERTRAIL_TOOLS`) they allow every tool on every document. Add only the servers you need.

```json
{
  "mcpServers": {
    "papertrail-db": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/papertrail", "python", "-m", "mcp_servers.db_server"],
      "env": {
        "DATABASE_URL": "postgresql+psycopg://papertrail_app:papertrail@127.0.0.1:5432/papertrail",
        "DATABASE_URL_READONLY": "postgresql+psycopg://papertrail_reader:reader@127.0.0.1:5432/papertrail"
      }
    },
    "papertrail-reports": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/papertrail", "python", "-m", "mcp_servers.reports_server"]
    }
  }
}
```

For Claude Code: `claude mcp add papertrail-db -- uv run --directory /path/to/papertrail python -m mcp_servers.db_server`. Then ask, for example: "Which vendors sent more than one invoice this month? Make me an Excel file of them."

## Known limitations

- **Single user, no login.** The API listens on 127.0.0.1 only and refuses requests from other web origins. Do not expose it to a network.
- **One document per file.** The intake agent notices when a file holds several documents and says so, but only the first is extracted.
- **No handwriting.** Tesseract reads printed text. Handwritten amounts end up in review or are missed.
- **Duplicates of unreadable scans are found by their text.** A scan that stored nothing is matched with stored invoices by invoice number and total. If OCR garbled both of those as well, a later copy is not recognised.
- **Vendor details are never overwritten automatically.** The first document that names a vendor sets its GSTIN and address. A wrong value there is corrected in review, not by later documents.
- **Multi-line values.** Addresses and other values that span lines are highlighted by their first line only.
- **Scheduled reports run only while the API is running.** If the computer sleeps through the scheduled time, the report still runs on waking, within an hour. Runs that fall while the API is stopped are skipped.
- **Cost figures are API list prices** as reported by Claude Code. On a subscription you pay your plan, not these amounts.
- **The evaluation uses synthetic documents.** Real invoices are messier, so expect lower accuracy on them.



[![Architecture diagram of aryansaraogi/papertrail](https://gitdiagram.com/aryansaraogi/papertrail/diagram.png)](https://gitdiagram.com/aryansaraogi/papertrail?utm_source=readme&utm_medium=picture)






More decisions and their reasons are in [DECISIONS.md](DECISIONS.md). The full specification is in [SPEC.md](SPEC.md).
