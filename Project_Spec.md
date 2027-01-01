# Hangar | CRM

A shared CRM built with Django, daisyUI and HTMX. It includes contacts, companies,
tasks, funding opportunities, a deal pipeline, email, templates, quotes, invoices and attachments.

## Run locally

Python 3.12 or newer and [uv](https://docs.astral.sh/uv/) are required.

```sh
cp -n config/settings.py.example config/settings.py
uv sync
uv run python manage.py migrate
uv run python manage.py createsuperuser
uv run python manage.py runserver
```

The copy command leaves an existing settings file unchanged. The example uses
development defaults; set a unique `DJANGO_SECRET_KEY`, disable `DJANGO_DEBUG`,
and configure allowed hosts and HTTPS before deployment. Keep local settings,
environment files, database files, uploaded files and encryption keys private.

Open <http://127.0.0.1:8000/> and sign in with the superuser. The database and
uploaded files are local (`db.sqlite3` and `media/`). The initial pipeline stages
can be edited in Django administration. daisyUI and HTMX are bundled locally.
The theme follows your system by default. Use the top-right button to switch
between pastel (light) and dim (dark); a manual choice is saved in the current
browser and overrides the system preference. Dim uses its secondary color for
primary controls instead of its default green.

Dashboard graphs show each user's last 30 days of recorded metric totals. A
snapshot is saved or updated when that user visits the dashboard, so missed days
appear as gaps and history begins with the first visit. The task total is personal;
the other totals reflect shared records. Pipeline snapshots use the exchange
rates in effect at the time and are shown only for the current reporting
currency; unavailable totals remain gaps.
The contacts metric shows contacts created in the current calendar month over
the total number of non-archived contacts, using the configured time zone.
Archived contacts are excluded from both numbers; the graph tracks the total.

## Access

All signed-in users can read the shared CRM records and download attachments.
Mailboxes themselves are private to the connecting user, but email
activity explicitly linked to a CRM contact, including saved sent-message
bodies, is shared. A user without additional
permissions is a read-only viewer. In **Administration → Groups**, create an
editor group and grant the relevant CRM **add** and **change** permissions;
assign users to it. Sending and linking email requires **Can add email activity**.
Managing pipeline stages and users requires appropriate Django admin access.
The first superuser has all permissions. This is not a tenant-isolated application.

On a contact's Details card, users with permission to change contacts can
double-click a field to change it inline. Keyboard users can focus a field and
press Enter or Space. Save or cancel each change before leaving the field.
Click the company name to open its details, or double-click the Company label
to change the association.
Use the page's Edit button for names and other contact settings.
The contacts table shows newest contacts first by default. Click a column heading to sort ascending, click again to
sort descending, and click a third time to hide rows with missing values in that
column and sort ascending. Click once more to show all rows and start the cycle again.

Funding opportunities have a type (Grant, VC or Unknown) and can have an optional start date and call website.
Their details show the linked contact and provide a button to
compose an email. Notes and emails sent from an opportunity are linked to that
opportunity; sent emails also appear on the selected contact's page. Deleting
an opportunity deletes its notes but keeps its email activity unlinked.
Users with permission to change funding opportunities can double-click a
detail (or focus it and press Enter or Space) to edit it. Double-click the
Contact, Deal, or Call website label to edit those fields without opening their
links. The linked deal value is read-only.
Funding statuses Won, Closed and Lost count as completed. Marking an opportunity
complete sets its status to Closed; reopening it sets the status to Open.
The dashboard shows up to six shared, non-archived and incomplete funding
opportunities, ordered by due date with undated opportunities last.

### Export all data

Administrators (staff users) can choose **Export All Data** from the account menu,
above **Email configuration**, to download an Excel workbook. Separate sheets
contain contacts, companies, deals, tasks, funding opportunities, notes, email templates and activity,
sales documents, line items, attachment metadata, stages, exchange rates,
dashboard history and basic user profiles. Archived records are included.
Email activity includes saved sent-message bodies.
Relation ID columns link records across sheets. Dates include their timezone
where applicable; decimal amounts are exported as text to preserve precision.
Uploaded file contents, passwords and mailbox credentials
are not exported. This workbook is not a replacement for database and media backups.

## Connect email

The mailbox connection uses password authentication over IMAP and SMTP with
certificate-verified SSL/TLS 1.2 or newer. The example settings use placeholder
IMAP and SMTP hosts, with ports 993 and 465 respectively. Administrators can
set the initial defaults with `MAIL_IMAP_HOST`, `MAIL_IMAP_PORT`, `MAIL_SMTP_HOST`
and `MAIL_SMTP_PORT`. Each user can change their own settings; both servers must
support implicit TLS, not STARTTLS.

Generate a Fernet key once and store it securely outside the database:

```sh
uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Store the key in `~/.config/hangar-crm/mailbox.key` with owner-only permissions,
or set `MAIL_CREDENTIAL_ENCRYPTION_KEY` in the server's environment. Alternatively,
set `MAIL_CREDENTIAL_KEY_FILE` to a different protected file path. The file is
read at startup and is never automatically regenerated. Keep the key across
restarts and back it up separately from the database. Do not commit the key or
mailbox passwords. Serve the CRM over HTTPS except when accessing it locally.

Each user opens **Email configuration** in the account menu and enters their
mailbox address, password, and IMAP and SMTP server names and ports. Enter the
password again when changing settings. Only use servers you trust with your
password. **Test connection** checks IMAP and SMTP without saving or sending an
email; re-enter the password afterward to save. Both IMAP and SMTP login are also
checked before changes are saved; a failed
check leaves the previous configuration untouched. Existing accounts continue
using the environment defaults until their personal settings are saved. The CRM
opens the inbox at `/email/` (old `/outlook/` links redirect there). The page
shows a table skeleton immediately while HTMX fetches messages, with a retry
option if loading fails. The CRM displays the latest 30 inbox messages and sends plain-text
email; open a received message to link it to a contact. Newly sent message
bodies are saved with their activity and can be opened from the contact page.
Older sent messages may not have a saved body. SMTP does not guarantee a copy in the Sent folder; the CRM does not
save one there. The CRM does not sync other folders, conversation threads or
attachments, and messages over 10 MB cannot be opened. Email templates support `{first_name}`, `{last_name}`, and
`{company}`; select a contact and template and review the message before sending.
Changing or losing the encryption key requires users to reconnect. Disconnecting
deletes the saved mailbox password. Previous Microsoft Graph accounts are no
longer used; their old encrypted token records remain in the database, and
previously linked activity is retained. Revoke any old Microsoft application
consent separately if needed.

To email several contacts, select **Send to multiple contacts** on the compose
page. Search contacts by name, email, company, tags or temperature and select
them individually or use **Select all matching contacts**. Selections outside
the current search are preserved. Compose one draft; each contact receives a separate message with
their own placeholder values. Contacts need valid,
distinct email addresses. Results show which messages were submitted or
definitely not sent. If delivery is uncertain, check before retrying to avoid
duplicates; only confirmed failures are selected automatically for retry.

## Reminders

Give task owners an email address, set a reminder time, and configure a real
Django email backend, for example SMTP:

```sh
export DJANGO_EMAIL_BACKEND="django.core.mail.backends.smtp.EmailBackend"
export DJANGO_EMAIL_HOST="smtp.example.com"
export DJANGO_EMAIL_PORT="587"
export DJANGO_EMAIL_USE_TLS="1"
export DJANGO_EMAIL_HOST_USER="your-smtp-user"
export DJANGO_EMAIL_HOST_PASSWORD="your-smtp-password"
export DJANGO_FROM_EMAIL="crm@example.com"
```

Run `uv run python manage.py send_reminders` periodically using a scheduler.
Run only one instance at a time. Failed reminders remain pending and the command
exits with an error; monitor it. The default development console backend cannot
send reminders. Times use `DJANGO_TIME_ZONE` (default `UTC`).

## Sales documents and uploads

Deal values have a currency. The dashboard converts open deal totals to EUR by
default; set `CRM_REPORTING_CURRENCY` to another ISO 4217 code and restart Django
to change it. Administrators maintain exchange rates under **Administration →
Exchange rates**: enter the value of one currency unit in EUR (EUR itself is
always 1). Rates are manual and must be kept up to date; no automatic exchange
rate service is used. If a deal has no currency or any required rate is missing,
the dashboard marks the total unavailable instead of displaying a partial total.
Pipeline amounts are rounded to the nearest whole unit for display only.
Quote and invoice amounts are currency-neutral; agree on a single currency for
those documents.
Deals remain active through their expected expiration date in `DJANGO_TIME_ZONE`.
Starting the following day, expired deals are excluded from the dashboard's
open deal count and pipeline totals. Closed-stage deals are also excluded.
Existing deals without an expiration date are marked "No expiry date" and remain
in the pipeline until a date is set. New deals default to one calendar month
from the current date; the expiration date can be changed or cleared.
New quotes suggest a `Q-` number based on existing numbers. Suggestions are not
reserved, so check the number if another user is creating a quote at the same time.
Quotes and invoices are basic tracking documents, not accounting software:
they do not handle payments, invoice numbering rules, tax jurisdiction, legal
business details or multi-currency conversion. Review PDFs for your jurisdiction
before sending them. Uploads are limited to 10 MB and an extension allowlist;
they are served as downloads only to signed-in users, but are not malware-scanned.

## Contacts and follow-ups

Creating a contact automatically creates a task assigned to the creator, due the
next day. The country may be suggested from the email domain; this is only an
estimate and can be changed or cleared. Users with company creation permission
can add a company by name while creating a contact. Existing contacts are not
changed automatically after the initial migration, which fills blank countries
where an email domain suggests one.

On the contacts list, users with the appropriate permissions can select
contacts for bulk temperature or status changes, archiving, or deletion. Select
the desired temperature or status before applying a change. New contacts that
are Cold for at least 30 days are automatically changed to Frozen, including
after a bulk update. Archived contacts can be found with
**Include archived** and restored by editing them. Deletion requires
confirmation: linked note and attachment records are deleted, while tasks,
deals, email activity, quotes and invoices are kept but unlinked. Uploaded
files remain in storage.

### Import the AiVisualMRO workbook

The `import_aivisualmro` management command is specific to the `Main` and
`Not_that_important` sheets in the AiVisualMRO workbook. Back up the database
before applying migrations or importing. Preview first, using an existing active
user as the author of the imported notes:

```sh
uv run python manage.py migrate
uv run python manage.py import_aivisualmro "AiVisualMRO Clients V1.4.xlsx" --username USERNAME --report preview.csv
```

The report lists every non-empty row as ready, review, skipped, or previously
imported. Matching email addresses (including additional addresses in the
workbook) and matching full names are flagged for review, including matches
against archived contacts. Ambiguous company matches are also flagged. Review
the indicated sheet and row numbers before importing; no existing contact is
automatically merged or updated.

```sh
uv run python manage.py import_aivisualmro "AiVisualMRO Clients V1.4.xlsx" --username USERNAME --commit --report import.csv
```

Only ready rows are imported. After reviewing a duplicate, you can explicitly
import it as a **separate** contact with `--approve-row Main:2` (repeat the
option for multiple rows). This does not merge records. Other review issues
must be resolved separately. Reports are never overwritten.

The importer preserves the source row in a contact note, including additional
or unparseable email text. The first valid email is used as the primary email;
if a name is missing, its email prefix is used as the first name. Date-only
rows are skipped. The second sheet's contacts receive the `Not_Important` tag
and no company unless one is added later. No follow-up tasks are created.
Imported source rows are recorded to prevent reimporting the same workbook;
changing the workbook creates a new fingerprint, so review duplicates again.
Reports and backups may contain sensitive CRM information; store them securely.

## AI assistant

An optional assistant panel (**✨ Ask AI** in the header) answers questions using a
local [Ollama](https://ollama.com) model, so CRM data stays on your machine. To enable it:

```sh
ollama pull qwen3:4b
ASSISTANT_ENABLED=1 uv run python manage.py runserver
```

`OLLAMA_URL` (default `http://127.0.0.1:11434`), `OLLAMA_MODEL` (default `qwen3:4b`) and
`OLLAMA_TIMEOUT` (seconds, default 60) can be changed with environment variables. Keep Ollama
bound to localhost; setting `OLLAMA_NO_CLOUD=1` for the Ollama server disables its cloud features.

The model only turns the question into filters; the CRM runs a fixed, read-only query and shows the
result, so the assistant cannot change or send anything. It searches and counts contacts, deals,
tasks and funding opportunities. The answer shows which filters were applied, so check them to see
how the question was understood.

### Contacts

Any of these filters can be combined:

| Filter | Example wording |
| --- | --- |
| Temperature (hot, warm, cold, frozen) | "Which contacts are hot?" |
| Status | "Which contacts are warm and qualified?" |
| Company name, industry word or tag | "Which contacts are from an airline company?" |
| Name | "Find John Smith" |
| Country | "Contacts in Germany" |
| Job title | "Directors added in the last 2 weeks" |
| Date added | "Warm contacts added this year" |
| Not emailed by you | "Who has gone cold in the last 6 weeks?" |

Filters can be mixed, for example "Hot contacts at airlines I haven't emailed in a month", and
"How many qualified contacts do we have?" returns a count with the list.

- Different filters must all match; several values of one filter match any ("hot or warm").
- New cold contacts added 30 or more days ago count as frozen.
- Company, industry and tag words are matched against company names, company tags and contact
  tags. It does not know a company's industry unless the name or a tag says so.
- "Not emailed" means no outgoing email from you logged in the CRM within the period (30 days by
  default), with never-emailed contacts first. Contacts added within the period are excluded.
  Emails sent outside the CRM are not counted.
- Exclusions ("not cold", "except airlines") are not supported.
- Django also checks the question for temperatures, "qualified", "disqualified", "nurture" and
  existing tags, in case the model misses one.

### Deals, tasks and funding

| Subject | Filters | Example wording |
| --- | --- | --- |
| Deals | open, closed, expired, stage, expected close or expiry date | "Which deals are closing this month?" |
| Tasks | open or completed, priority, due date | "What are my overdue tasks?" |
| Funding | grant or VC, status, priority, due date | "Which grants are due in the next 30 days?" |

All three can also be narrowed to your own records ("my", "do I have") or to a name or keyword
("deals with Acme").

- By default deals are the open, unexpired ones (as on the dashboard) and tasks and funding are
  those not completed. Naming a stage or funding status includes completed or closed records.
- Deal answers include the total value in the reporting currency; "biggest deals" sorts by each
  deal's own, unconverted value.
- Dates understood: overdue, today, tomorrow, soon, this or next week, this or next month, this year
  and "in the next N days, weeks or months". "Soon" means this week and next week (Monday to
  Sunday). Other date wording, filtering by amount and filtering by creation date are refused.

Archived records are excluded from all answers.

Other questions, including those about emails, quotes or invoices, or combining two subjects
("contacts with open deals"), receive a list of supported examples. New question types are added in
`crm/assistant/intents.py`.

## REST API

A JSON API built with [Django Ninja](https://django-ninja.dev/) is served under
`/api/`. Signed-in users can browse interactive documentation at
<http://127.0.0.1:8000/api/docs> (OpenAPI schema: `/api/openapi.json`).

Issue a token for a user; the key is printed only once and only its hash is stored:

```sh
uv run python manage.py create_api_token alex --name "Reporting script"
curl -H "Authorization: Bearer crm_..." http://127.0.0.1:8000/api/contacts
```

Tokens can be reviewed and revoked (deleted) in **Administration → API tokens**.
A browser session is also accepted; unsafe methods then require a CSRF token.

The API applies the same rules as the web interface: every signed-in user can
read, while creating, editing (`PATCH`) and deleting require the corresponding
Django model permissions. Writes are validated by the same forms, so new contacts
receive a follow-up task, deal and task owners default to the caller and omitted
fields take their usual defaults. Validation errors return `422` with field-level
details.

| Resource | Endpoints |
|---|---|
| Contacts, companies, deals, tasks, email templates | `GET` list, `POST`, `GET`/`PATCH`/`DELETE` `/{id}` |
| Sales documents | As above; `items` replaces all line items; totals are computed |
| Notes | List, create (exactly one of `contact`, `company` or `deal`), retrieve |
| Attachments | List, multipart upload, retrieve, `/{id}/download` |
| `/me`, `/users`, `/stages` | Current user and permissions, active users, pipeline stages |

Lists are paginated with `limit` (default 50, maximum 200) and `offset`, and return
`{"items": [...], "count": n}`. Lists support filters such as `q`, `archived=true`,
`stage`, `owner`, `completed` and related record IDs; see the documentation page.
Decimal amounts are returned as strings to preserve precision.

## Production and testing

The default settings are **development-only**. Before deploying, set
`DJANGO_DEBUG=0`, a long random `DJANGO_SECRET_KEY`, and comma-separated
`DJANGO_ALLOWED_HOSTS`; provide HTTPS, a production application server,
secure static file serving, access-controlled backups of both the database and
media, and a reliable scheduler. Configure trusted proxy/HTTPS and CSRF settings
for your environment and review `uv run python manage.py check --deploy`.
SQLite is intended for local or small single-server deployments; plan a suitable
database and migration before scaling. Back up the mailbox encryption key
separately from the database. Do not expose the development server publicly.

Run the automated tests with:

```sh
uv run python manage.py test crm
```
