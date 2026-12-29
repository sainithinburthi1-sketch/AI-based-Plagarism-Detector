# Running the optional features

Start with the [standard setup](../README.md). The default app uses SQLite or the configured PostgreSQL database, pySBD, NumPy vector search and synchronous scans. No SMTP, Redis or database extension is required. Set environment variables in the process or hosting dashboard before startup. Flask does not read this project's example file.

## Documents and OCR

Select up to five files in the checker. Each file uses its own request and creates a separate history entry. Results can be revisited using the filename buttons. One unreadable file does not discard other results. Uploaded files are checked against the selected sources. To compare assignments with each other, add the source documents to the reference library first.

Install the Tesseract executable and put it on PATH for local OCR. Both Docker images include English, Hindi and Telugu packs. Set `OCR_LANG=eng+hin+tel` for combined recognition. The checker defaults to English and supports Hindi, Telugu and mixed mode via ocr_language. The repository uploader uses the server default. Images are limited to 12 megapixels. Each PDF can have up to eight pages without selectable text, including blank pages. OCR runs locally with ten seconds allowed per page. Mixed pages with a selectable header and a scanned body may need manual extraction. Review OCR output for errors.

Citation hints flag bracketed numeric references and parenthesized years. The text remains in the score because these patterns cannot verify attribution. Inspect the matched sentence and the original source before drawing conclusions.

## Model and cache

Install `python -m pip install -r requirements-extended.txt` in addition to the chosen model requirements for the following optional backends. For containers, build a derived image and install the extras before changing to the application user.

- Set `SENTENCE_ENGINE=spacy` for the English spaCy sentencizer. The lightweight default uses pySBD. Both split at Indic danda punctuation.
- Set `VECTOR_SEARCH=faiss` for exact normalized inner-product search with a flat index per batch. NumPy is the default. Neither implementation discards later batches. TF-IDF vocabulary fitting still uses the complete library in memory. Reduce document sizes on memory-constrained instances.
- The first semantic comparison stores reference embeddings in the database. Later scans reuse them by document ID, model, revision, backend, version and chunk contents. Queries and online snippets are excluded. Deleting a reference cascades to its cached vectors. Bump `EMBEDDING_VERSION` if replacing local model files in place. Existing cache rows remain until the document is removed.
- PostgreSQL users can provision the `vector` extension and set `PGVECTOR_CACHE=1` on the app and worker to store native pgvector rows. Otherwise SQLAlchemy uses binary batches. Retrieval and ranking run in the application.
- For multilingual experiments use the PyTorch installation and set `SEMANTIC_MODEL=sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` or point it at a local snapshot. Use `SEMANTIC_REVISION` to pin an alternate Hub model. The free ONNX image uses a pinned multilingual MiniLM model with up to 128 tokens per chunk. Hindi and Telugu exact text checks work independently of model performance. Telugu translation matching is unreliable. The English benchmark does not validate cross-language accuracy. Tune thresholds on labelled pairs for each language. Prefer HTML exports for Indic scripts.

## Background scans

Install the extras on the web host and worker. Configure a private Redis instance, set `REDIS_URL` on both processes and use the same persistent `DATABASE_URL`, model configuration and production `SECRET_KEY`. Start the worker with `python -m celery -A jobs:queue worker --pool=solo --loglevel=WARNING`. The dashboard requests background mode automatically. The worker handles searching, scoring and saving. File parsing and OCR run before enqueueing.

Redis receives extracted text. Use private transport, appropriate access controls and a retention policy. Result metadata expires after 30 minutes. Pending tasks expire after 15 minutes. Do not set REDIS_URL until the worker is available. The free Docker image runs a single in-process Celery consumer with a private ephemeral Redis instance on loopback when REDIS_URL is unset. The web process and consumer share one model. A restart clears pending jobs. PostgreSQL retains completed scans. The free image uses FAISS and installs the vector extension on PostgreSQL if needed.

## Accounts

For HTTPS delivery set RESEND_API_KEY and RESEND_FROM privately in Render. Use a verified sender and a sending-only key. Never commit either value. Without delivery credentials the recovery page allows signed-in users to issue a 90-day single-use code after confirming their password. Generating a code replaces any previous code. Save it before signing out. Users who never saved a code or verified their inbox cannot recover a lost password.

Verification, reset and saved recovery codes use exactly six digits, including leading zeros. Five incorrect six-digit guesses invalidate the code. Rotating SECRET_KEY invalidates outstanding codes. Request a fresh code after upgrading from the previous format.

If ADMIN_USER_ID is unset, ADMIN_VERIFIED_EMAIL grants dashboard access only after verification of that exact address. A display name, unverified address or saved recovery code cannot grant the role.


Set `SMTP_HOST`, `SMTP_FROM`, `SMTP_PORT` (implicit TLS, default 465), and, if authentication is needed, `SMTP_USER` and `SMTP_PASSWORD`. Signed-in users can verify a recovery address using their current password and a single-use email code. The login page then supports password resets using the username and a new 15-minute code. A completed reset revokes prior sessions. Users without a verified address cannot reset by email.

To grant admin access, identify the trusted account's immutable ID in the private database with a parameterized lookup on the users table and set `ADMIN_USER_ID` to that ID. The dashboard at `/admin` shows retained scan and document counts and supports suspension and reactivation. It does not show document contents. No public username grants administrator rights.
