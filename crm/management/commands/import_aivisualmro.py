import csv
import hashlib
import re
from collections import Counter, defaultdict
from pathlib import Path
from zipfile import BadZipFile

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.core.validators import validate_email
from django.db import transaction
from openpyxl import load_workbook

from crm.models import Company, Contact, ContactImportRow, Note


HEADERS = {
    "Main": ["Name", "Email", "Company", "Relevant", "Hot/Cold", "Description", "Contact log", "ToDO", "Other Information"],
    "Not_that_important": ["", "Full Name", "Email", "Date", "last contacted", "Type"],
}
EMAIL_RE = re.compile(r"(?<![\w.+-])[\w.!#$%&'*+/=?^`{|}~-]+@[\w-]+(?:\.[\w-]+)+(?![\w.-])")


def text(value):
    return "" if value is None else str(value).strip()


def emails_in(value):
    emails = []
    for match in EMAIL_RE.finditer(value):
        email = match.group()
        try:
            validate_email(email)
        except ValidationError:
            continue
        if email.casefold() not in {item.casefold() for item in emails}:
            emails.append(email)
    return emails


def normalized(value):
    return " ".join(value.split()).casefold()


class Command(BaseCommand):
    help = "Preview or import the AiVisualMRO workbook without creating follow-up tasks."

    def add_arguments(self, parser):
        parser.add_argument("workbook")
        parser.add_argument("--username", required=True, help="Active user who will author imported notes")
        parser.add_argument("--commit", action="store_true", help="Import eligible rows; default is preview only")
        parser.add_argument("--report", help="Write a new CSV report at this path (never overwrites)")
        parser.add_argument(
            "--approve-row", action="append", default=[], metavar="SHEET:ROW",
            help="After review, import this duplicate row as a separate contact; repeat as needed",
        )

    def handle(self, *args, workbook, username, commit, report, approve_row, **options):
        user = get_user_model().objects.filter(username=username, is_active=True).first()
        if user is None:
            raise CommandError("The note author must be an existing active user.")
        approved = set()
        for item in approve_row:
            sheet, separator, number = item.rpartition(":")
            if not separator or sheet not in HEADERS or not number.isdigit() or int(number) < 2:
                raise CommandError(f"Invalid approved row: {item!r}. Use SHEET:ROW.")
            approved.add((sheet, int(number)))

        try:
            contents = Path(workbook).read_bytes()
            from io import BytesIO
            book = load_workbook(BytesIO(contents), read_only=True, data_only=False)
        except (OSError, BadZipFile, ValueError) as exc:
            raise CommandError(f"Cannot read workbook: {exc}") from exc
        workbook_hash = hashlib.sha256(contents).hexdigest()
        rows = []
        try:
            if set(book.sheetnames) != set(HEADERS):
                raise CommandError("Workbook must contain exactly the Main and Not_that_important sheets.")
            for sheet_name, expected in HEADERS.items():
                sheet = book[sheet_name]
                iterator = sheet.iter_rows()
                header_cells = next(iterator, ())
                headers = [text(cell.value) for cell in header_cells]
                if headers[:len(expected)] != expected:
                    raise CommandError(f"Unexpected headers in sheet {sheet_name!r}.")
                for number, cells in enumerate(iterator, 2):
                    values = [text(cell.value) for cell in cells]
                    if not any(values):
                        continue
                    name_index, email_index = (0, 1) if sheet_name == "Main" else (1, 2)
                    name = values[name_index]
                    email_value = values[email_index]
                    emails = emails_in(email_value)
                    if not name and emails:
                        name = emails[0].split("@", 1)[0]
                    parts = name.split(maxsplit=1)
                    row = {
                        "sheet": sheet_name, "number": number, "values": values,
                        "headers": headers, "emails": emails,
                        "first_name": parts[0] if parts else "",
                        "last_name": parts[1] if len(parts) > 1 else "",
                        "company": values[2] if sheet_name == "Main" else "",
                        "temperature": values[4].lower() if sheet_name == "Main" else "",
                        "formula": any(cell.data_type == "f" for cell in cells),
                    }
                    rows.append(row)
        finally:
            book.close()

        email_rows = defaultdict(set)
        name_rows = defaultdict(set)
        for row in rows:
            key = (row["sheet"], row["number"])
            for email in row["emails"]:
                email_rows[email.casefold()].add(key)
            if row["first_name"]:
                name_rows[normalized(f'{row["first_name"]} {row["last_name"]}')].add(key)
        existing_emails = defaultdict(list)
        existing_names = defaultdict(list)
        for contact in Contact.objects.all().iterator():
            if contact.email:
                existing_emails[contact.email.casefold()].append(contact.pk)
            existing_names[normalized(f"{contact.first_name} {contact.last_name}")].append(contact.pk)
        existing_companies = defaultdict(list)
        for company in Company.objects.all():
            existing_companies[normalized(company.name)].append(company)
        imported = {
            (item.sheet, item.row_number): item.contact_id
            for item in ContactImportRow.objects.filter(workbook_hash=workbook_hash)
        }

        results = []
        with transaction.atomic():
            for row in rows:
                key = (row["sheet"], row["number"])
                reason = ""
                contact_id = ""
                status = "ready"
                if key in imported:
                    status, reason = "already_imported", "Previously imported; not recreated"
                    contact_id = imported[key] or ""
                elif row["sheet"] == "Not_that_important" and not row["first_name"] and not row["emails"] and all(
                    not value for index, value in enumerate(row["values"]) if index != 4
                ):
                    status, reason = "skipped", "Date-only row"
                elif row["formula"]:
                    status, reason = "review", "Formula cell requires review"
                elif not row["first_name"]:
                    status, reason = "review", "No usable name or email"
                elif len(row["first_name"]) > 100 or len(row["last_name"]) > 100 or len(row["company"]) > 200:
                    status, reason = "review", "Name or company exceeds CRM field length"
                elif row["temperature"] and row["temperature"] not in Contact.Temperature.values:
                    status, reason = "review", "Unknown temperature"
                elif len(existing_companies[normalized(row["company"])]) > 1:
                    status, reason = "review", "Multiple existing companies match"
                else:
                    matching_rows = set()
                    matching_contacts = set()
                    for email in row["emails"]:
                        matching_rows.update(email_rows[email.casefold()] - {key})
                        matching_contacts.update(existing_emails[email.casefold()])
                    name = normalized(f'{row["first_name"]} {row["last_name"]}')
                    matching_rows.update(name_rows[name] - {key})
                    matching_contacts.update(existing_names[name])
                    if (matching_rows or matching_contacts) and key not in approved:
                        details = [f"{sheet}:{number}" for sheet, number in sorted(matching_rows)]
                        details += [f"contact #{pk}" for pk in sorted(matching_contacts)]
                        status, reason = "review", "Possible duplicate: " + ", ".join(details)

                if status == "ready" and commit:
                    company = None
                    if row["company"]:
                        matches = existing_companies[normalized(row["company"])]
                        if matches:
                            company = matches[0]
                        else:
                            company = Company(name=row["company"])
                            company.full_clean()
                            company.save()
                            existing_companies[normalized(company.name)].append(company)
                    contact = Contact(
                        first_name=row["first_name"], last_name=row["last_name"],
                        email=row["emails"][0] if row["emails"] else "", company=company,
                        temperature=row["temperature"],
                        tags="Not_Important" if row["sheet"] == "Not_that_important" else "",
                    )
                    contact.full_clean()
                    contact.save()
                    source = [f'AiVisualMRO import: {row["sheet"]}, row {row["number"]}']
                    for index, value in enumerate(row["values"]):
                        if value:
                            label = row["headers"][index] if index < len(row["headers"]) else ""
                            source.append(f"{label or f'Column {index + 1}'}: {value}")
                    Note.objects.create(contact=contact, author=user, body="\n".join(source))
                    ContactImportRow.objects.create(
                        workbook_hash=workbook_hash, sheet=row["sheet"], row_number=row["number"], contact=contact
                    )
                    contact_id = contact.pk
                    status = "imported"
                    if contact.email:
                        existing_emails[contact.email.casefold()].append(contact.pk)
                    existing_names[normalized(f"{contact.first_name} {contact.last_name}")].append(contact.pk)
                results.append([row["sheet"], row["number"], status, reason, contact_id])

            if report:
                try:
                    with open(report, "x", newline="", encoding="utf-8") as output:
                        writer = csv.writer(output)
                        writer.writerow(["sheet", "row", "status", "reason", "contact_id"])
                        writer.writerows(results)
                except OSError as exc:
                    raise CommandError(f"Cannot write report: {exc}") from exc

        for sheet, number, status, reason, contact_id in results:
            self.stdout.write(f"{sheet}:{number} {status}" + (f" — {reason}" if reason else ""))
        counts = Counter(result[2] for result in results)
        self.stdout.write(("Import" if commit else "Preview") + ": " + ", ".join(
            f"{count} {status}" for status, count in sorted(counts.items())
        ))
