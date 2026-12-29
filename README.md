# VeriTextAI — AI-Assisted Plagiarism Screening

**Live demo:** [Open VeriTextAI — AI Plagiarism Detector](https://veritextai.onrender.com/)

Create a free demo account to try document scanning, semantic similarity detection and PDF/HTML reports. The free hosting may take a minute to wake up after inactivity; avoid uploading confidential documents to the public demo.

A Python/Flask application that compares TXT, PDF, DOCX, PNG and JPEG files against a private reference library and optional online sources. It combines normalized exact text matching, word n-gram TF-IDF and pretrained Sentence-Transformers embeddings, with an explainable sentence-level dashboard.

**Important:** this is a similarity screening tool, not proof of plagiarism, authorship, or originality. Results depend on the available sources and chosen thresholds. A missing result is **not assessed**, not 100% original.

[17-second walkthrough](docs/walkthrough.mp4) · [Sample PDF](docs/sample-report.pdf) · [API examples](docs/api.md) · [Optional features and setup](docs/operations.md)

![Scan results in the local dashboard](docs/results.jpg)

| Pasted text | Sentence comparison |
|---|---|
| ![Sample input](docs/sample.jpg) | ![Review a matched source](docs/comparison.jpg) |

## Features

- Batch scanning of up to five files, local OCR for scanned PDF pages and PNG/JPEG images, and citation hints in reports.
- Full reference coverage in batches, persistent embedding cache and optional FAISS search or pgvector storage.
- Optional background scans, verified email recovery and administrator usage controls. See [configuration](docs/operations.md).

- File upload and pasted text, drag-and-drop, adjustable match thresholds and a demo.
- Account registration/login, private reference libraries, CSRF protection and authenticated scan/report access.
- Verbatim, near-copy, possible paraphrase and no-detected-match results, with source comparison.
- Optional online checks compare selected phrases with Mwmbl and other public web pages, search snippets, Crossref metadata and English Wikipedia. The scan lists providers that returned usable sources. Results are partial.
- Local SQLite or PostgreSQL database, saved text-based scans (latest 50 per account), HTML/PDF reports.
- Semantic-model status, search coverage, and clear fallback/partial-analysis messages.
- Unit/API/DOM tests, GitHub Actions, Docker and a deployment blueprint.

## Quick start (Windows / VS Code)

Python 3.12 is the tested version. Use the repository's existing name (including the original spelling).

```powershell
git clone https://github.com/sainithinburthi1-sketch/AI-based-Plagarism-Detector.git
cd AI-based-Plagarism-Detector
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python app.py
```

On Linux/macOS use `python3.12 -m venv .venv` and `source .venv/bin/activate`. Visit **http://127.0.0.1:5000**, create an account, click **Load Sample Text** and run a local scan. Each new account starts with two sample reference documents. The first semantic scan downloads a pretrained MiniLM model; subsequent scans use cached weights.

For a lightweight/offline setup, install `requirements-core.txt` instead and set `SEMANTIC_ENABLED=0`. The tool reports the TF-IDF fallback explicitly. Enable online search only if you agree to send selected text phrases to an external search service.

## Architecture

```mermaid
flowchart TD
    A[Browser / account session] --> B[Flask REST API / CSRF protection]
    B --> C[Document parser and local OCR]
    B --> D[(Private SQLite or PostgreSQL library)]
    B --> E[Optional bounded HTTPS search]
    C --> F[Sentence and chunk segmentation]
    D --> F
    E --> F
    F --> G[Normalized exact text + TF-IDF]
    F --> H[MiniLM embeddings + cosine similarity]
    G --> I[Match classification & source coverage]
    H --> I
    I --> J[Dashboard + saved scan + HTML/PDF reports]
    J --> D
```

| File | Responsibility |
|---|---|
| `app.py` | Flask routes, validation, sessions, rate limiting and orchestration |
| `document_parser.py` | Bounded file extraction and format validation |
| `plagiarism_engine.py` | Exact/lexical/semantic matching, classification, source summaries |
| `repository_manager.py` | SQLAlchemy persistence, user-scoped libraries and history |
| `web_searcher.py` | Opt-in external search, safe bounded HTTPS retrieval |
| `reports.py`, `templates/report.html` | Server-side exports of saved scans |
| `templates/`, `static/` | Flask templates and vanilla JavaScript/CSS |
| `tests/` | Python and DOM smoke tests |
| `evaluation/` | Independent paraphrase benchmark script and metrics |

## How scoring works

1. Input is divided into sentence-like chunks (long chunks are split).
2. Exact normalized text is matched directly. A high lexical score (default near-copy threshold 88%) is labelled a **near-copy**, not verbatim.
3. The pretrained MiniLM model produces embeddings. Cosine similarity and TF-IDF are evaluated independently for possible matches. A high semantic score is only a **possible paraphrase**; it is never classified as verbatim on that basis alone.
4. With default possible-paraphrase threshold 74% (and separate 40% lexical fallback threshold), chunks below the thresholds are labelled **no detected match**. The thresholds are adjustable and are not universal probabilities.
5. **Detected text share** is the percentage of input words in flagged chunks. It is not the fraction of words actually copied, and the category percentages are counts of chunks rather than counts of words.
6. If no sources are available, the score is null and the dashboard reports insufficient evidence. Web searches use a limited sample of phrases and excerpts, so results are marked partial.

The original AI model is **pretrained**, not trained from scratch. The engine pins the default model revision, uses CPU inference and falls back to lexical matching when the model is unavailable. English is the default. Multilingual embeddings are configurable with the PyTorch backend. Citation markers are hints for human review and do not lower the score. Long inputs and the reference library are intentionally bounded for predictable performance.

## Evaluation and tests

![Document checks by method](docs/checks.svg)

The hybrid detector passed all eight **synthetic regression cases** in each tested configuration. These checks exercise full-document behavior and include a match beyond reference 500. They do not estimate real-world accuracy. [Cases, timings and limitations](evaluation/README.md#document-regression-checks)

The weekly and manually triggered encoder workflow tests both real model backends and pgvector. The primary CI workflow keeps the lexical fallback covered.

**Measured benchmark:** On 1,725 held-out MRPC sentence pairs, the calibrated hybrid detector achieved 77.31% precision, 79.60% recall and 78.44% F1 (70.90% accuracy). The threshold was selected using the separate validation split. The original 68% hybrid threshold had higher positive F1 but more false positives. The lexical-only fallback is substantially weaker.

The independent Microsoft Research Paraphrase Corpus (MRPC) benchmark measures **sentence-pair paraphrase equivalence**, not academic misconduct or internet search completeness. See [evaluation details](evaluation/README.md) and the reproducible script.

Run the standard test suite:

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q
npm ci
npm test
```

The automated suite covers authentication, CSRF, two-user isolation, uploads, file parsing, similarity semantics, fallback, missing sources, bounded web destinations, history and HTML/PDF export. The DOM smoke test uses Flask-rendered HTML with mocked network responses; it does not prove real-browser layout.

To test with the actual pretrained model installed, run:

```bash
RUN_SEMANTIC_TEST=1 python -m pytest -q
```

On PowerShell, use `$env:RUN_SEMANTIC_TEST="1"` before running pytest. Optional evaluation dependencies are in `requirements-eval.txt`.

## Configuration and deployment

| Environment variable | Default / purpose |
|---|---|
| `SECRET_KEY` | Random per-process local secret; required (32+ characters) in production |
| `APP_ENV` | `development`; use `production` with HTTPS to set secure cookies |
| `DATABASE_URL` | SQLite database at `data/veritext_v2.db`; supports PostgreSQL/psycopg |
| `DATA_DIR` | Persistent data directory for SQLite |
| `ALLOW_REGISTRATION` | `1`; set to `0` after provisioning accounts if desired |
| `ENABLE_WEB_SEARCH` | `1`; can disable server-wide; per-scan web search is off by default |
| `SEMANTIC_ENABLED` | `1`; set to `0` for lexical-only mode |
| `SEMANTIC_MODEL` | Default pinned MiniLM model; can be an installed local model path |
| `PORT` | `5000` with development server |

**Docker local demo**

1. Copy `.env.example` to `.env` and set a strong generated secret:
   `python -c "import secrets; print(secrets.token_hex(32))"`.
2. Run `docker compose up --build`.
3. Open `http://127.0.0.1:8000`. Docker uses persistent local data/model cache volumes.

For a public deployment use HTTPS, set `APP_ENV=production`, configure a strong secret and a persistent database. The included `render-production.yaml` is an optional production Render blueprint for Docker + PostgreSQL; review hosting costs, memory limits (Torch model loading), egress and database backups before provisioning. No hosting is automatically created by this repository. The bundled Gunicorn configuration uses one worker; scale with shared rate limiting and a background job queue if needed.

### Upgrade from the original JSON app

The new application requires individual user accounts. It creates a new database and does **not** automatically transfer old shared JSON history or uploads into an account (there is no reliable way to identify their owners). Existing `data/history.json` and `data/repository/` files are left untouched. Back them up and manually re-upload the documents you own into your new private account.

## API routes

All `/api/` endpoints require login. Mutating requests also require the session's `X-CSRF-Token` header. The authenticated dashboard provides this automatically.

| Method | Endpoint | Purpose |
|---|---|---|
| GET | `/health` | Basic process health |
| POST | `/api/check` | Compare uploaded file or pasted JSON/form text |
| GET | `/api/repository` | Private library metadata |
| POST | `/api/repository/upload` | Add a reference |
| DELETE | `/api/repository/<id>` | Delete one's own reference |
| GET / DELETE | `/api/history` | List or clear one's own scan history |
| GET | `/api/scans/<id>` | Read a saved scan |
| GET | `/api/scans/<id>/report/html` | Download HTML |
| GET | `/api/scans/<id>/report/pdf` | Download PDF |
| POST | `/api/export-report` | Export a saved scan using its ID and optional format |

JSON scan example: `{"text":"Example document to compare.","check_local":true,"check_web":false,"exact_threshold":88,"paraphrase_threshold":74,"fallback_threshold":40}`.

## Limits and responsible use

- Request limit 16 MB; extracted text limit 50,000 characters; PDF limit 100 pages; maximum 250 query chunks. MAX_REFERENCE_SENTENCES controls batch size (default 3,000). Every batch is processed.
- Convert legacy binary DOC to DOCX. OCR supports up to eight pages without selectable text per PDF.
- References store extracted text and metadata, not original file blobs. Saved scans contain submitted text and source excerpts; clearing history deletes saved scan records. Use encrypted storage/backups for sensitive material.
- Web fetches validate every public HTTPS destination and redirect, pin the resolved IP for TLS requests, set timeouts and cap response size. External search and websites can block or omit results, so coverage remains incomplete.
- Search is opt-in and may disclose short document phrases externally. Never enable it for confidential material without permission.
- This app is not a substitute for human review; quoted, cited, commonly used or independently written material can match.
- Single-instance application limits are in process. For high-traffic use, add distributed rate limiting, hardened file-processing workers, retention controls, database backups and a formal security review.
- PDF uses basic built-in fonts; use the HTML report for text with scripts unsupported by these fonts.

## Future work

- Validate citation matching and multilingual detection on independently labelled academic documents.
- Measure retrieval coverage and cold versus cached latency at larger library sizes.
- Add mixed-layout OCR and embedded Indic fonts to PDF reports.

## License

MIT — see [LICENSE](LICENSE). Author: Sainithinburthi.

### Free Render portfolio demo

Use the default `render.yaml` (or equivalent `render-free.yaml`) as the Render Blueprint path for an explicitly free
web service and PostgreSQL database. The free image (`Dockerfile.free`)
uses quantized multilingual MiniLM with a disk-backed vocabulary, FAISS, PostgreSQL vector storage and a local Redis queue consumed by a Celery thread. Each reference batch contains up to 500 chunks. Jobs in progress can be lost when the free service restarts.
The English benchmark above was measured under different model settings. Test multilingual results separately.
The original Dockerfile and render-production.yaml remain available for production
deployments. Render's free web services sleep after inactivity, have shared
monthly usage limits, and its free databases expire after 30 days; this
deployment is a public demo, not permanent storage. Do not upload confidential
documents. Upgrade the database before expiration to retain accounts and
documents. See https://render.com/docs/free.
