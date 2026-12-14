# Folio

Folio is a ZAR invoice and credit-note workspace. An uploader checks Gemini's extraction against the original PDF. Reviewer, Manager and Finance normally decide the three stages in order. Admin can decide each stage in sequence, including all three on the same document. The role inbox shows work awaiting the signed-in person.

## Run locally

Use Python 3.12. From the repository root on Windows:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
Copy-Item .env.example .env
.\.venv\Scripts\python app.py
```

If an environment file already exists, edit it in place. Open **http://127.0.0.1:8000**. On macOS or Linux use `python3 -m venv .venv` and `.venv/bin/python`. Set the Gemini key and restart the service to enable extraction and insights. Document review, approvals and reports work independently of Gemini once a draft exists.

On the first local start with an empty SQLite database, the service generates five separate passwords and writes the logins to **private/test-logins.txt**. Share that file privately with the evaluator. Each environment creates its own credentials. The running service reads password hashes from SQLite. Keep the plaintext handoff, environment files, and database outside the static site and version control.

## Architecture and configuration

The frontend is accessible HTML, CSS and browser JavaScript in `public/`. Flask serves JSON endpoints. Waitress runs the service. Render Postgres (or SQLite locally) stores the users, hashed session tokens, PDFs, extracted fields, decisions and AI usage. Keeping the PDF bytes and metadata together allows an atomic upload and a single persistent database backup. Eight-hour bearer sessions live in browser session storage. Each protected request resolves the current role from the database.

| Environment variable | Purpose |
| --- | --- |
| GEMINI_API_KEY | Backend-only Google API key |
| GEMINI_MODEL | Primary model, defaults to `gemini-3.5-flash-lite` |
| GEMINI_FALLBACK | Second attempt, defaults to `gemini-3.6-flash` |
| DATABASE_URL | Render Postgres connection string. Leave unset for local SQLite. |
| ADMIN_PASSWORD, REVIEWER_PASSWORD, MANAGER_PASSWORD, FINANCE_PASSWORD, VIEWER_PASSWORD | Separate generated secrets for first-time PostgreSQL setup |
| DATA_DIR | Private SQLite directory, locally `data` |
| HANDOFF_DIR | Private first-start credential directory, locally `private` |
| PORT, BIND_HOST | Local HTTP port and address, defaults to 8000 and loopback |
| RENDER_ORIGIN | Netlify build environment only, e.g. `https://YOUR-SERVICE.onrender.com` |

## Roles and document access

Every role can upload, review its own extraction, submit, correct its returned documents, run reports, and download submitted documents. Drafts are private to their owner and Admin. Reports cover the shared finance workspace. All roles may export the reports they can read.

| Role | Additional permissions |
| --- | --- |
| Viewer | Upload and track documents |
| Reviewer | Decide stage 1 |
| Manager | Decide stage 2 |
| Finance | Decide stage 3 |
| Admin | Approve or reject at any stage, add members, change roles |

Admin is exempt from separation of duties and may approve or reject even their own uploads. Other roles cannot decide on their own uploads or approve multiple stages of the same document, including after role changes or resubmission. Each decision records the signed-in user, stage, time and comment.

## Workflow

1. Upload a readable PDF up to 8 MiB. The server checks extension, signature, page parsing, file hash, then semantic document type using Gemini. Unrelated documents, unreadable sources, and service failures produce distinct messages.
2. Compare the original with extracted fields. Check uncertain values and ensure that the source currency is ZAR. Correct type, number, vendor, date, gross amount, and VAT before submitting. Store positive magnitudes for invoices and credits.
3. Identical bytes are blocked. The server checks normalized references across submitted documents and warns on matching vendor and gross amount. A possible match requires acknowledgement. Each check excludes the document being edited.
4. Submission starts a new round at stage 1 (Reviewer or Admin). Each mutation takes a transaction-scoped PostgreSQL advisory lock or a local SQLite write lock and checks the document revision. A stale or competing decision must reload. The backend derives the next stage and records actor, timestamp (UTC), round, stage, action and comment.
5. Rejection requires a reason and immediately returns the document to its owner. Resubmission restarts stage 1 and preserves prior events. The in-app Inbox refreshes its count every 30 seconds while visible and updates after local actions.

## Reports and exports

The default report includes **all submitted statuses**, including rejected documents. Choose Approved to report only approved spend. Date filters use the issue date and include both endpoints. Amount filters use the original positive gross amount for both document types. Credits then reduce totals. Currency calculations use integer cents. The dashboard, report views, PDF, Excel and insight payload share the same signed report calculation.

The four report views cover spend by month, vendors, approval status and VAT. Exports include the filtered documents and grouped figures. A R1,150 invoice including R150 VAT and a R230 credit note including R30 VAT yield **R920 net spend**, **R120 net VAT**, and **R800 excluding VAT**.

## Gemini and usage

Model IDs are configurable. The account check calls the Google model metadata endpoint for each configured ID and checks for generateContent support. The extraction sends the source PDF only to the server-configured Gemini endpoint. AI Insights calculates the charts, checks and recommendations locally. Approval rate counts approved documents divided by all filtered documents. Supplier concentration and credit percentages use gross invoices. A high invoice exceeds three times the median of at least four filtered invoices. The latest monthly percentage compares consecutive recorded calendar months with a positive prior total. Filters can select partial months.

Only Generate insights calls Gemini. It sends compact rand totals and up to six monthly totals, excluding vendor names, document numbers and PDF content. Summaries target 150 words with a 200-word maximum and a 512-token output setting. The database keeps up to 200 successful summaries keyed by filtered report data and prompt. Identical results reuse the same entry across authorised workspace readers. Concurrent requests share a three-minute claim. A failed attempt releases the claim. Invalid requests and authentication failures skip fallback. See [Google's model catalog](https://ai.google.dev/gemini-api/docs/models).

Each provider attempt has an operation ID, document ID for extraction, purpose, ordinal, requested model, reported model version, success flag and provider-reported token counts. The raw usage metadata preserves any additional billing categories. Missing values remain null. A failed attempt is committed independently, including when the document cannot be created. A fallback shares the original operation ID. Usage records are private to the backend database for cost analysis.

## Testing

```powershell
.\.venv\Scripts\python -m pip install -r requirements-dev.txt
.\.venv\Scripts\python -m playwright install chromium
.\.venv\Scripts\python -m pytest -q
.\.venv\Scripts\python scripts/check_gemini.py
```

For an installed Chrome binary, set `CHROME_PATH` to its full path instead of installing Chromium. Automated tests create isolated temporary databases, users and synthetic PDFs. They cover direct API permissions, logins, validation, duplicates, concurrent decisions, role changes, correction, resubmission, audit history, filters, exports, token accounting, process restart, and a browser workflow with mobile-width checks. Set FOLIO_TEST_POSTGRES to a disposable PostgreSQL connection URL to exercise PostgreSQL in separate test schemas. Otherwise the suite uses temporary SQLite files.

The deterministic suite substitutes Gemini responses. The separate check requires a valid key, uses an image-only invoice PDF, a text credit note, and an unrelated PDF, performs real extractions and a real insight request, and prints reported model versions and usage.

## Deployment

1. Push the tested Git history to the public GitHub repository. Review the tracked file list and history for secrets before pushing.
2. Create a Render Blueprint from `render.yaml`. Confirm both the web service and Postgres show Free. Supply GEMINI_API_KEY in Render. The Blueprint connects DATABASE_URL automatically. Use a new database for this deployment. Local SQLite records are separate.

   In the web service Environment tab, privately copy each generated password. The login emails are admin@folio.test, reviewer@folio.test, manager@folio.test, finance@folio.test and viewer@folio.test. Match each email to its role's password variable above. Only the initial database setup reads these passwords. Changing the variables later does not reset accounts.
3. Import the same commit in Netlify. Set `RENDER_ORIGIN` to the Render service's HTTPS origin and deploy. The build creates a same-origin API proxy and publishes only `public/`. The browser receives no Gemini or hosting credentials.
4. Open a fresh browser session on Netlify. Upload synthetic documents, compare fields, complete three decisions as distinct accounts, export reports, and verify the PDF and Excel totals. Restart Render and confirm an authorized download matches its original bytes.
5. Download the GitHub source ZIP for the tested commit. Compare the extracted files with that revision and hand off the private logins separately.

Free Render Postgres expires after 30 days and has a 1 GB limit. Export any needed data before expiry. A sleeping web service may take a minute to wake up. [Render Free limits](https://render.com/docs/free)
