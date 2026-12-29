import csv
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from openpyxl import Workbook

from .models import Company, Contact, ContactImportRow, Note, Task


class AiVisualMROImportTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("importer")
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "contacts.xlsx"
        workbook = Workbook()
        main = workbook.active
        main.title = "Main"
        main.append(["Name", "Email ", "Company", "Relevant", "Hot/Cold", "Description", "Contact log", "ToDO", "Other Information "])
        main.append(["Alice Example", "alice@example.com\nother@example.com", "Example Ltd", 5, "Warm", "Description", "Yesterday", "Call", "Extra"])
        main.append(["", "prefix@example.org", "", "", "Cold"])
        main.append(["Duplicate Person", "duplicate@example.com", "", "", "Cold"])
        other = workbook.create_sheet("Not_that_important")
        other.append(["", "Full Name", "Email", "Date", "last contacted", "Type"])
        other.append(["", "Duplicate Person", "duplicate@example.com"])
        other.append(["", "Solo", "solo@example.com", "A date", "Another date", "Customer"])
        other.append(["", "", "", "", "Date only"])
        workbook.save(self.path)

    def run_import(self, *args, **kwargs):
        output = StringIO()
        call_command("import_aivisualmro", str(self.path), "--username", "importer", *args, stdout=output, **kwargs)
        return output.getvalue()

    def test_preview_commit_report_and_repeat(self):
        report = Path(self.directory.name) / "preview.csv"
        output = self.run_import("--report", str(report))
        self.assertIn("3 ready", output)
        self.assertIn("2 review", output)
        self.assertIn("1 skipped", output)
        self.assertEqual(Contact.objects.count(), 0)
        with report.open(newline="", encoding="utf-8") as file:
            results = list(csv.DictReader(file))
        self.assertEqual(len(results), 6)
        self.assertEqual(results[2]["status"], "review")
        self.assertIn("Not_that_important:2", results[2]["reason"])

        output = self.run_import("--commit")
        self.assertIn("3 imported", output)
        self.assertEqual(Contact.objects.count(), 3)
        self.assertEqual(ContactImportRow.objects.count(), 3)
        self.assertEqual(Task.objects.count(), 0)
        alice = Contact.objects.get(first_name="Alice")
        self.assertEqual((alice.last_name, alice.email, alice.company.name, alice.temperature),
                         ("Example", "alice@example.com", "Example Ltd", "warm"))
        note = Note.objects.get(contact=alice)
        self.assertEqual(note.author, self.user)
        self.assertIn("other@example.com", note.body)
        self.assertIn("ToDO: Call", note.body)
        self.assertTrue(Contact.objects.filter(first_name="prefix", email="prefix@example.org").exists())
        solo = Contact.objects.get(first_name="Solo")
        self.assertEqual(solo.tags, "Not_Important")
        self.assertIsNone(solo.company)
        self.assertIn("last contacted: Another date", solo.note_set.get().body)

        self.run_import("--commit")
        self.assertEqual(Contact.objects.count(), 3)
        self.assertEqual(Note.objects.count(), 3)
        self.run_import("--commit", "--approve-row", "Main:4")
        self.assertEqual(Contact.objects.count(), 4)
        self.assertEqual(Task.objects.count(), 0)
        self.assertIn("review", self.run_import())

    def test_existing_contacts_and_ambiguous_companies_are_reviewed(self):
        Contact.objects.create(first_name="Existing", email="other@example.com", archived=True)
        Company.objects.create(name="example ltd")
        Company.objects.create(name="Example Ltd")
        output = self.run_import("--commit")
        self.assertIn("Main:2 review", output)
        self.assertFalse(Contact.objects.filter(first_name="Alice").exists())
        self.assertFalse(Company.objects.filter(name="Example Ltd", contact__first_name="Alice").exists())

    def test_report_failure_rolls_back_and_bad_approval_is_rejected(self):
        with self.assertRaises(CommandError):
            self.run_import("--commit", "--report", str(Path(self.directory.name) / "missing" / "report.csv"))
        self.assertEqual(Contact.objects.count(), 0)
        self.assertEqual(Company.objects.count(), 0)
        self.assertEqual(Note.objects.count(), 0)
        with self.assertRaises(CommandError):
            self.run_import("--approve-row", "Main:1")

    def test_deleted_imported_contact_is_not_recreated(self):
        self.run_import("--commit")
        Contact.objects.get(first_name="Solo").delete()
        output = self.run_import("--commit")
        self.assertIn("Not_that_important:3 already_imported", output)
        self.assertFalse(Contact.objects.filter(first_name="Solo").exists())
