# Scan API

Use the same-origin session cookie obtained through registration or login. HTML forms use the hidden csrf_token field. For API writes read the signed-in dashboard's csrf-token meta tag and send its value in the X-CSRF-Token header. The [endpoint table](../README.md) covers history, files and report exports.

## Create a scan

Send JSON to `POST /api/check` or multipart form data with a file field. Use one request per file.

```json
{"text":"A child rides a bike.","check_local":true,"check_web":false,"background":true}
```

A synchronous response returns HTTP 200 with a saved scan. If a worker is configured and background is true, expect HTTP 202 with a signed ticket. Poll `GET /api/jobs/<ticket>` every two seconds until HTTP 200. A 202 response indicates the job is still pending. Tickets expire after 30 minutes and are bound to the account. A saved scan can be fetched with `GET /api/scans/<scan_id>`.

- Compare documents_compared with reference_count. Reference_sentences counts all analyzed chunks. Web coverage can be partial even if all retrieved snippets were analyzed.
- overall_score is the percentage of input words in flagged chunks. Null means insufficient evidence. Match details are in sentence_results, including citation_hint on assessed chunks.
- engine identifies hybrid, tfidf or none. model identifies the active encoder on hybrid scans.
- Use the saved scan ID for `GET /api/scans/<scan_id>/report/pdf` or replace pdf with html.

Invalid input returns 400, missing sessions 401, invalid CSRF 403, missing records or expired tickets 404 and rate limits 429. A worker failure can return 500. A retry may create a second saved scan.
