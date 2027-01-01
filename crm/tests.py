from datetime import date, datetime, timedelta, timezone as datetime_timezone
from decimal import Decimal
from io import BytesIO, StringIO
from importlib import import_module
import smtplib
from types import SimpleNamespace
from unittest.mock import patch

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.apps import apps
from django.conf import settings
from django.db import connection
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from . import mailbox
from .models import (
    Attachment, Company, Contact, DashboardSnapshot, Deal, EmailActivity, EmailTemplate, ExchangeRate,
    FundingOpportunity, LineItem, MailAccount, Note, OutlookAccount, SalesDocument, Stage, Task,
)


class CRMTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser("alex", password="strong-password", email="alex@example.com")
        self.client.force_login(self.user)
        self.company = Company.objects.create(name="Acorn", tags="partner")
        self.contact = Contact.objects.create(first_name="Sam", last_name="Lee", email="sam@example.com", company=self.company)

    def test_contact_detail_notes_activity_is_last_panel(self):
        Note.objects.create(body="Contact note", author=self.user, contact=self.contact)
        EmailActivity.objects.create(user=self.user, contact=self.contact, subject="Contact email", recipient=self.contact.email)
        response = self.client.get(reverse("resource_detail", args=["contacts", self.contact.pk]))
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        headings = [
            '>Details</h2>', '>Related tasks</h2>', '>Documents &amp; files</h2>',
            '>Deals</h2>', '>Notes &amp; activity</h2>',
        ]
        positions = [content.index(heading) for heading in headings]
        self.assertEqual(positions, sorted(positions))
        self.assertEqual(content.count(headings[-1]), 1)
        self.assertContains(response, 'class="detail-grid contact-detail-grid"')
        self.assertContains(response, 'class="surface panel contact-details"')
        self.assertContains(response, 'class="surface panel contact-notes-activity"')
        self.assertContains(response, "Contact note")
        self.assertContains(response, "Contact email")
        self.assertContains(response, reverse("add_note", args=["contacts", self.contact.pk]))

    def test_company_detail_notes_activity_keeps_its_position(self):
        response = self.client.get(reverse("resource_detail", args=["companies", self.company.pk]))
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertLess(content.index(">Notes &amp; activity</h2>"), content.index(">Related tasks</h2>"))
        self.assertNotContains(response, "contact-detail-grid")

    def test_contact_inline_edit_renders_and_updates_each_detail(self):
        other_company = Company.objects.create(name="Other company")
        values = {
            "company": str(other_company.pk), "job_title": "Engineer", "email": "new@example.com",
            "phone": "555-0100", "location": "GB", "original_source": "referral",
            "status": "working", "temperature": "hot", "tags": "priority",
        }
        page = self.client.get(reverse("resource_detail", args=["contacts", self.contact.pk]))
        self.assertNotContains(page, 'class="btn btn-ghost btn-sm contact-field-edit"')
        self.assertNotContains(page, 'aria-label="View company')
        self.assertContains(page, f'href="{reverse("resource_detail", args=["companies", self.company.pk])}"')
        edit_url = reverse("resource_edit", args=["contacts", self.contact.pk])
        self.assertContains(page, f'href="{edit_url}">Edit</a>')
        self.assertLess(page.content.index(edit_url.encode()), page.content.index(b">Write email</a>"))
        self.assertContains(page, 'aria-keyshortcuts="Enter Space"', count=len(values))
        for field_name, value in values.items():
            url = reverse("contact_inline_field", args=[self.contact.pk, field_name])
            with self.subTest(field=field_name):
                self.assertContains(page, f'id="contact-field-{field_name}"')
                self.assertContains(page, f'hx-get="{url}"')
                editor = self.client.get(url)
                self.assertContains(editor, f'name="{field_name}"')
                self.assertContains(editor, 'name="csrfmiddlewaretoken"')
                response = self.client.post(url, {field_name: value, "first_name": "Tampered"})
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, f'id="contact-field-{field_name}"')
                self.contact.refresh_from_db()
                actual = self.contact.company_id if field_name == "company" else getattr(self.contact, field_name)
                self.assertEqual(str(actual), value)
                self.assertEqual(self.contact.first_name, "Sam")
                self.assertContains(self.client.get(url, {"display": "1"}), f'id="contact-field-{field_name}"')
                if field_name == "company":
                    self.assertContains(response, f'href="{reverse("resource_detail", args=["companies", other_company.pk])}"')
        self.assertContains(self.client.get(reverse("resource_detail", args=["contacts", self.contact.pk])), "Other company")
        response = self.client.post(reverse("contact_inline_field", args=[self.contact.pk, "company"]), {"company": ""})
        self.assertContains(response, "—")
        self.assertNotContains(response, 'href=')

    def test_contact_inline_edit_validation_and_temperature_dependency(self):
        email_url = reverse("contact_inline_field", args=[self.contact.pk, "email"])
        response = self.client.post(email_url, {"email": "not-an-email"})
        self.assertContains(response, "Enter a valid email address.")
        self.contact.refresh_from_db()
        self.assertEqual(self.contact.email, "sam@example.com")
        response = self.client.post(email_url, {})
        self.assertContains(response, "Submit a value for this field.")
        self.contact.refresh_from_db()
        self.assertEqual(self.contact.email, "sam@example.com")

        company_url = reverse("contact_inline_field", args=[self.contact.pk, "company"])
        self.assertContains(self.client.post(company_url, {"company": "__new__"}), "Select a valid choice")
        self.assertEqual(self.client.get(reverse("contact_inline_field", args=[self.contact.pk, "archived"])).status_code, 404)
        self.assertEqual(self.client.post(reverse("contact_inline_field", args=[self.contact.pk, "first_name"]), {"first_name": "No"}).status_code, 404)

        Contact.objects.filter(pk=self.contact.pk).update(status=Contact.Status.WORKING, temperature="")
        status_url = reverse("contact_inline_field", args=[self.contact.pk, "status"])
        response = self.client.post(status_url, {"status": Contact.Status.NEW})
        self.contact.refresh_from_db()
        self.assertEqual(self.contact.temperature, Contact.Temperature.COLD)
        self.assertContains(response, 'id="contact-field-temperature"')
        self.assertContains(response, 'hx-swap-oob="outerHTML"')
        self.assertContains(response, "Cold")
        temperature_url = reverse("contact_inline_field", args=[self.contact.pk, "temperature"])
        self.client.post(temperature_url, {"temperature": ""})
        self.contact.refresh_from_db()
        self.assertEqual(self.contact.temperature, Contact.Temperature.COLD)
        Contact.objects.filter(pk=self.contact.pk).update(status=Contact.Status.WORKING)
        self.client.post(temperature_url, {"temperature": ""})
        self.contact.refresh_from_db()
        self.assertEqual(self.contact.temperature, "")

    def test_contact_inline_edit_requires_permission_and_csrf(self):
        url = reverse("contact_inline_field", args=[self.contact.pk, "email"])
        viewer = get_user_model().objects.create_user("inline_viewer")
        self.client.force_login(viewer)
        page = self.client.get(reverse("resource_detail", args=["contacts", self.contact.pk]))
        self.assertNotContains(page, 'aria-keyshortcuts="Enter Space"')
        self.assertNotContains(page, 'aria-label="Edit email"')
        self.assertNotContains(page, reverse("resource_edit", args=["contacts", self.contact.pk]))
        self.assertContains(page, f'href="{reverse("resource_detail", args=["companies", self.company.pk])}"')
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.post(url, {"email": "changed@example.com"}).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(url, HTTP_HX_REQUEST="true").status_code, 401)
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.user)
        self.assertEqual(csrf_client.post(url, {"email": "changed@example.com"}).status_code, 403)
        self.contact.refresh_from_db()
        self.assertEqual(self.contact.email, "sam@example.com")

    def test_new_contact_defaults_to_cold_and_ages_to_frozen_after_month(self):
        contact = Contact.objects.create(first_name="Aging", status=Contact.Status.NEW)
        self.assertEqual(contact.effective_temperature, Contact.Temperature.COLD)

        Contact.objects.filter(pk=contact.pk).update(created_at=timezone.now() - timedelta(days=31))
        contact.refresh_from_db()
        self.assertEqual(contact.effective_temperature, Contact.Temperature.FROZEN)

        Contact.apply_temperature_aging()
        contact.refresh_from_db()
        self.assertEqual(contact.temperature, Contact.Temperature.FROZEN)

    def test_export_download_contains_crm_sheets_archived_records_and_safe_values(self):
        self.contact.archived = True
        self.contact.save(update_fields=["archived"])
        self.company.name = "=1+1"
        self.company.save(update_fields=["name"])
        stage = Stage.objects.get(name="New")
        deal = Deal.objects.create(
            name="Export deal", owner=self.user, company=self.company, contact=self.contact,
            stage=stage, value="123.45", currency="EUR", archived=True,
        )
        Task.objects.create(title="Export task", owner=self.user, deal=deal, archived=True, completed=True)
        Note.objects.create(body="Export note", author=self.user, contact=self.contact)
        EmailTemplate.objects.create(name="Export template", subject="Subject", body="Template body")
        EmailActivity.objects.create(user=self.user, contact=self.contact, subject="Export email", body="=sent body", recipient=self.contact.email)
        document = SalesDocument.objects.create(kind="quote", number="EXPORT-1", deal=deal)
        LineItem.objects.create(document=document, description="Export item", quantity="2", unit_price="10")
        Attachment.objects.create(title="Export attachment", file="attachments/example.txt", uploaded_by=self.user)
        ExchangeRate.objects.create(currency="USD", eur_per_unit="0.912345678901")
        DashboardSnapshot.objects.create(
            user=self.user, date=timezone.localdate(), contact_count=1,
            deal_count=1, task_count=1, reporting_currency="EUR",
        )
        OutlookAccount.objects.create(user=self.user, encrypted_cache=b"private-token", account_id="private-account")
        response = self.client.get(reverse("export_data"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        self.assertIn('attachment; filename="hangar-crm-', response["Content-Disposition"])
        self.assertIn("no-store", response["Cache-Control"])
        workbook = load_workbook(BytesIO(b"".join(response.streaming_content)))
        response.close()
        self.assertEqual(workbook.sheetnames, [
            "Contacts", "Companies", "Deals", "Tasks", "Notes", "Email templates",
            "Email activity", "Sales documents", "Line items", "Attachments",
            "Stages", "Exchange rates", "Dashboard history", "Users",
        ])
        for sheet in workbook:
            self.assertGreater(sheet.max_row, 1, sheet.title)
            self.assertEqual(sheet.freeze_panes, "A2")
        contacts = list(workbook["Contacts"].values)
        self.assertTrue(contacts[1][contacts[0].index("archived")])
        self.assertEqual(contacts[1][contacts[0].index("company_id")], self.company.pk)
        self.assertEqual(workbook["Companies"]["B2"].value, "=1+1")
        self.assertEqual(workbook["Companies"]["B2"].data_type, "s")
        activity = workbook["Email activity"]
        activity_headers = [cell.value for cell in activity[1]]
        body_cell = activity.cell(row=2, column=activity_headers.index("body") + 1)
        self.assertEqual(body_cell.value, "=sent body")
        self.assertEqual(body_cell.data_type, "s")
        deals = list(workbook["Deals"].values)
        self.assertEqual(deals[1][deals[0].index("value")], "123.45")
        self.assertEqual(deals[1][deals[0].index("created_at")], deal.created_at.isoformat())
        users = list(workbook["Users"].values)
        self.assertNotIn("password", users[0])
        self.assertNotIn("Outlook accounts", workbook.sheetnames)
        self.assertNotIn("private-token", str([list(sheet.values) for sheet in workbook]))

    def test_export_requires_administrator_and_menu_position_is_correct(self):
        response = self.client.get("/")
        content = response.content.decode()
        self.assertLess(content.index(">Rates</a>"), content.index(">Export All Data</a>"))
        self.assertLess(content.index(">Export All Data</a>"), content.index(">Email configuration</a>"))
        self.assertLess(content.index(">Email configuration</a>"), content.index(">Sign out</button>"))
        self.assertEqual(self.client.post(reverse("export_data")).status_code, 405)
        staff = get_user_model().objects.create_user("export_admin", is_staff=True)
        self.client.force_login(staff)
        self.assertContains(self.client.get("/"), "Export All Data")
        response = self.client.get(reverse("export_data"))
        self.assertEqual(response.status_code, 200)
        response.close()
        viewer = get_user_model().objects.create_user("export_viewer")
        self.client.force_login(viewer)
        self.assertNotContains(self.client.get("/"), "Export All Data")
        self.assertContains(self.client.get("/"), "Email configuration")
        self.assertEqual(self.client.get(reverse("export_data")).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(reverse("export_data")).status_code, 302)

    def test_export_empty_sheets_and_excel_limits(self):
        Note.objects.create(body="x" * 32_768, author=self.user)
        response = self.client.get(reverse("export_data"), follow=True)
        self.assertContains(response, "Data export failed:")
        self.assertContains(response, "cell text limit")
        Note.objects.all().delete()
        response = self.client.get(reverse("export_data"))
        workbook = load_workbook(BytesIO(b"".join(response.streaming_content)))
        response.close()
        self.assertEqual(workbook["Notes"].max_row, 1)
        self.assertEqual(workbook["Tasks"].max_row, 1)

    def test_authentication_required_for_records_and_files(self):
        self.client.logout()
        for path in ["/", "/records/contacts/", "/attachments/1/download/", "/email/", "/email/inbox/"]:
            self.assertEqual(self.client.get(path).status_code, 302)

    def test_theme_switch_is_available_before_and_after_login(self):
        response = self.client.get("/")
        sidebar, main = response.content.decode().split("</aside>", 1)
        self.assertNotIn('id="theme-toggle"', sidebar)
        header, _ = main.split("</header>", 1)
        self.assertIn('id="theme-toggle"', header)
        self.assertIn('aria-label="Account menu for alex"', header)
        self.assertIn('action="/accounts/logout/"', header)
        self.client.logout()
        response = self.client.get("/accounts/login/")
        self.assertContains(response, 'id="theme-toggle"')
        self.assertContains(response, 'crm/theme.js')
        self.assertContains(response, 'data-theme="pastel"')

    def test_incorrect_login_shows_floating_notification(self):
        self.client.logout()
        response = self.client.post("/accounts/login/", {
            "username": "invalid-user", "password": "invalid-password",
        })
        self.assertContains(response, '<div class="alert" role="alert">Your username or password was incorrect.</div>', count=1)
        notification, main = response.content.decode().split('<main class="main"', 1)
        self.assertIn('class="notification-stack"', notification)
        self.assertIn("Your username or password was incorrect.", notification)
        self.assertNotIn("Your username or password was incorrect.", main)

    def test_branding_is_visible_when_signed_in_and_signed_out(self):
        response = self.client.get("/")
        self.assertContains(response, "Hangar")
        self.assertContains(response, '<span class="brand-subtitle">| CRM</span>')
        self.client.logout()
        response = self.client.get("/accounts/login/")
        self.assertContains(response, "Hangar")
        self.assertContains(response, '<span class="brand-subtitle">| CRM</span>')

    def test_dashboard_records_daily_snapshots_and_graphs_gaps(self):
        today = timezone.localdate()
        for days_ago, count in [(4, 3), (2, 4), (1, 5), (30, 20)]:
            DashboardSnapshot.objects.create(
                user=self.user, date=today - timedelta(days=days_ago),
                contact_count=count, deal_count=0, task_count=0,
                pipeline_total="0", reporting_currency="EUR",
            )
        response = self.client.get("/")
        graph = response.context["graphs"]["contact_count"]
        self.assertEqual([point["value"] for point in graph["points"]], [3, 4, 5, 1])
        self.assertEqual(len(graph["lines"]), 2)
        self.assertContains(response, "Active contacts history, last 30 days")
        self.assertNotContains(response, "Last 30 days · recorded on visits")
        Contact.objects.create(first_name="Another")
        self.client.get("/")
        self.assertEqual(DashboardSnapshot.objects.filter(user=self.user, date=today).count(), 1)
        self.assertEqual(DashboardSnapshot.objects.get(user=self.user, date=today).contact_count, 2)

    @override_settings(TIME_ZONE="America/New_York")
    def test_dashboard_contacts_show_new_this_month_over_active_total(self):
        old = Contact.objects.create(first_name="Old")
        previous_year = Contact.objects.create(first_name="Previous year")
        future = Contact.objects.create(first_name="Future")
        archived = Contact.objects.create(first_name="Archived", archived=True)
        Contact.objects.filter(pk=self.contact.pk).update(
            created_at=datetime(2026, 1, 1, 5, tzinfo=datetime_timezone.utc),
            status=Contact.Status.WORKING,
        )
        Contact.objects.filter(pk=old.pk).update(
            created_at=datetime(2026, 1, 1, 4, 59, tzinfo=datetime_timezone.utc),
        )
        Contact.objects.filter(pk=previous_year.pk).update(
            created_at=datetime(2025, 1, 15, tzinfo=datetime_timezone.utc),
        )
        Contact.objects.filter(pk=future.pk).update(
            created_at=datetime(2026, 2, 1, 5, tzinfo=datetime_timezone.utc),
        )
        Contact.objects.filter(pk=archived.pk).update(
            created_at=datetime(2026, 1, 15, tzinfo=datetime_timezone.utc),
        )
        with patch("django.utils.timezone.now", return_value=datetime(2026, 1, 20, tzinfo=datetime_timezone.utc)):
            response = self.client.get("/")
            self.assertContains(response, "New / Active")
            self.assertContains(response, '<div class="metric-value">1 / 4</div>', html=True)
            self.assertEqual(DashboardSnapshot.objects.get(user=self.user, date=date(2026, 1, 19)).contact_count, 4)

            Contact.objects.update(archived=True)
            response = self.client.get("/")
            self.assertContains(response, '<div class="metric-value">0 / 0</div>', html=True)

    def test_pipeline_graph_excludes_missing_totals_and_other_currencies(self):
        today = timezone.localdate()
        for days_ago, total, currency in [(3, "100", "EUR"), (2, None, "EUR"), (1, "300", "USD")]:
            DashboardSnapshot.objects.create(
                user=self.user, date=today - timedelta(days=days_ago),
                contact_count=1, deal_count=0, task_count=0,
                pipeline_total=total, reporting_currency=currency,
            )
        other = get_user_model().objects.create_user("other")
        DashboardSnapshot.objects.create(
            user=other, date=today - timedelta(days=1), contact_count=99,
            deal_count=99, task_count=99, pipeline_total="999", reporting_currency="EUR",
        )
        response = self.client.get("/")
        graph = response.context["graphs"]["pipeline_total"]
        self.assertEqual([point["value"] for point in graph["points"]], [100, 0])
        self.assertEqual(graph["lines"], [])
        self.assertNotContains(response, "EUR 999")
        stage = Stage.objects.get(name="New")
        Deal.objects.create(name="Missing currency", stage=stage, owner=self.user, value="10")
        response = self.client.get("/")
        self.assertIsNone(DashboardSnapshot.objects.get(user=self.user, date=today).pipeline_total)
        self.assertEqual([point["value"] for point in response.context["graphs"]["pipeline_total"]["points"]], [100])

    def test_manage_rates_link_and_missing_rate_notice(self):
        stage = Stage.objects.get(name="New")
        Deal.objects.create(name="Dollar deal", stage=stage, owner=self.user, value="10", currency="USD")
        response = self.client.get("/")
        header, content = response.content.decode().split("</header>", 1)
        self.assertIn(">Rates</a>", header)
        self.assertIn("Uses manually maintained rates.", content)
        self.assertIn(">Rates</a>", content)

        ExchangeRate.objects.create(currency="USD", eur_per_unit=Decimal("0.9"))
        response = self.client.get("/")
        header, content = response.content.decode().split("</header>", 1)
        self.assertIn(">Rates</a>", header)
        self.assertNotIn("Uses manually maintained rates.", content)
        self.assertNotIn(">Rates</a>", content)
        self.assertContains(self.client.get("/records/contacts/"), ">Rates</a>")

        viewer = get_user_model().objects.create_user("viewer")
        self.client.force_login(viewer)
        self.assertNotContains(self.client.get("/"), ">Rates</a>")
        ExchangeRate.objects.filter(currency="USD").delete()
        response = self.client.get("/")
        self.assertContains(response, "Uses manually maintained rates.")
        self.assertNotContains(response, ">Rates</a>")

    def test_viewer_cannot_modify_shared_records_or_send_email(self):
        viewer = get_user_model().objects.create_user("viewer", password="strong-password")
        self.client.force_login(viewer)
        self.assertEqual(self.client.get("/records/contacts/").status_code, 200)
        self.assertEqual(self.client.post("/records/contacts/new/", {"first_name": "Unauthorized"}).status_code, 403)
        self.assertEqual(self.client.post(f"/records/contacts/{self.contact.pk}/note/", {"body": "No"}).status_code, 403)
        self.assertEqual(self.client.post("/outlook/compose/", {}).status_code, 403)
        self.assertEqual(self.client.post("/documents/new/", {}).status_code, 403)
        self.assertEqual(self.client.post("/attachments/new/", {}).status_code, 403)

    def test_dashboard_and_search_render_with_data(self):
        stage = Stage.objects.get(name="New")
        Deal.objects.create(name="Opportunity", company=self.company, stage=stage, owner=self.user, value="150.50")
        Task.objects.create(title="Follow up", owner=self.user, due_at=timezone.now())
        response = self.client.get("/")
        self.assertContains(response, "151")
        self.assertContains(response, "Follow up")
        response = self.client.get("/records/contacts/", {"q": "partner"}, HTTP_HX_REQUEST="true")
        self.assertContains(response, "Sam Lee")
        self.assertNotContains(response, "<html")
        self.assertNotContains(self.client.get("/records/contacts/", {"q": "missing"}), "Sam Lee")

    def test_dashboard_funding_panel_shows_upcoming_shared_opportunities(self):
        other_user = get_user_model().objects.create_user("other_funding_owner")
        now = timezone.now()
        dated = [
            FundingOpportunity.objects.create(
                title=f"Funding {day}", owner=other_user if day == 1 else self.user,
                due_at=now + timedelta(days=day),
                status=FundingOpportunity.Status.FUTURE if day == 1 else FundingOpportunity.Status.OPEN,
                type=FundingOpportunity.Type.GRANT,
            )
            for day in range(1, 7)
        ]
        undated = FundingOpportunity.objects.create(title="Undated funding", owner=self.user)
        FundingOpportunity.objects.create(title="Archived funding", owner=self.user, archived=True, due_at=now)
        FundingOpportunity.objects.create(title="Won funding", owner=self.user, status=FundingOpportunity.Status.WON, due_at=now)

        response = self.client.get(reverse("dashboard"))
        self.assertContains(response, "Funding Opportunities")
        self.assertContains(response, f'href="{reverse("resource_list", args=["funding"])}"')
        self.assertContains(response, f'href="{reverse("resource_detail", args=["funding", dated[0].pk])}"')
        self.assertContains(response, "Future · Grant")
        self.assertEqual(list(response.context["funding_opportunities"]), dated)
        self.assertNotContains(response, "Archived funding")
        self.assertNotContains(response, "Won funding")
        self.assertNotContains(response, "Undated funding")

        dated[-1].archived = True
        dated[-1].save(update_fields=["archived"])
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(list(response.context["funding_opportunities"]), [*dated[:-1], undated])
        self.assertContains(response, "No due date")

    def test_dashboard_funding_panel_empty_state(self):
        response = self.client.get(reverse("dashboard"))
        self.assertContains(response, "No open funding opportunities yet.")

    def test_contacts_search_button_is_available_without_javascript(self):
        response = self.client.get("/records/contacts/")
        self.assertContains(response, '<noscript><button class="btn btn-ghost" type="submit">Search</button></noscript>', html=True)
        response = self.client.get("/records/companies/")
        self.assertContains(response, '<button class="btn btn-ghost" type="submit">Search</button>', html=True)
        self.assertNotContains(response, "<noscript>")

    def test_contacts_default_to_newest_first(self):
        older = Contact.objects.create(first_name="Zulu")
        newest = Contact.objects.create(first_name="Alpha")
        tie = Contact.objects.create(first_name="Middle")
        archived = Contact.objects.create(first_name="Archived", archived=True)
        now = timezone.now()
        Contact.objects.filter(pk=self.contact.pk).update(created_at=now - timedelta(days=3))
        Contact.objects.filter(pk=older.pk).update(created_at=now - timedelta(days=2))
        Contact.objects.filter(pk__in=[newest.pk, tie.pk]).update(created_at=now - timedelta(days=1))
        Contact.objects.filter(pk=archived.pk).update(created_at=now)

        for headers in ({}, {"HTTP_HX_REQUEST": "true"}):
            with self.subTest(headers=headers):
                response = self.client.get("/records/contacts/", **headers)
                self.assertEqual([contact.pk for contact in response.context["records"]], [
                    tie.pk, newest.pk, older.pk, self.contact.pk,
                ])
                self.assertLess(response.content.index(b">Middle</a>"), response.content.index(b">Alpha</a>"))
        included = self.client.get("/records/contacts/", {"archived": "1"})
        self.assertEqual([contact.pk for contact in included.context["records"]][0], archived.pk)
        invalid = self.client.get("/records/contacts/", {"sort": "invalid"})
        self.assertEqual([contact.pk for contact in invalid.context["records"]][0], tie.pk)

    def test_contacts_sort_each_column_in_both_directions(self):
        self.company.name = "Zulu"
        self.company.save()
        self.contact.first_name = "Zed"
        self.contact.location = "ZW"
        self.contact.original_source = Contact.OriginalSource.WEBSITE
        self.contact.status = Contact.Status.WORKING
        self.contact.temperature = Contact.Temperature.WARM
        self.contact.tags = "zulu"
        self.contact.save()
        alpha = Contact.objects.create(
            first_name="amy", company=Company.objects.create(name="alpha"), location="AE",
            original_source=Contact.OriginalSource.EVENT, status=Contact.Status.QUALIFIED,
            temperature=Contact.Temperature.HOT, tags="alpha",
        )
        for column in ("name", "company", "location", "original_source", "status", "temperature", "tags"):
            for sort, expected in ((column, [alpha.pk, self.contact.pk]), (f"-{column}", [self.contact.pk, alpha.pk])):
                with self.subTest(sort=sort):
                    response = self.client.get("/records/contacts/", {"sort": sort})
                    self.assertEqual([contact.pk for contact in response.context["records"]], expected)
                    self.assertContains(response, f'aria-sort="{"descending" if sort.startswith("-") else "ascending"}"')

    def test_contact_sort_links_preserve_filters_and_search_preserves_sort(self):
        archived = Contact.objects.create(first_name="Sam Archived", archived=True)
        params = {"q": "Sam", "archived": "1", "sort": "name"}
        response = self.client.get("/records/contacts/", params)
        self.assertEqual([contact.pk for contact in response.context["records"]], [archived.pk, self.contact.pk])
        self.assertContains(response, 'href="?q=Sam&amp;archived=1&amp;sort=-name"')
        self.assertContains(response, '<input type="hidden" name="sort" value="name">', html=True)
        self.assertContains(response, 'aria-label="Sort by Name descending"')
        partial = self.client.get("/records/contacts/", params, HTTP_HX_REQUEST="true")
        self.assertContains(partial, 'href="?q=Sam&amp;archived=1&amp;sort=-name"')
        self.assertNotContains(partial, "<html")

    def test_contact_sort_third_click_hides_missing_values_and_cycles(self):
        self.contact.location = "GB"
        self.contact.original_source = Contact.OriginalSource.EVENT
        self.contact.tags = "partner"
        self.contact.save()
        missing = Contact.objects.create(first_name="Sam Missing", status=Contact.Status.WORKING)
        dash = Contact.objects.create(first_name="Sam Dash", tags="—", status=Contact.Status.WORKING)
        archived = Contact.objects.create(
            first_name="Sam Archived", company=Company.objects.create(name="Zulu"), archived=True,
        )

        for column in ("company", "location", "original_source", "temperature", "tags"):
            with self.subTest(column=column):
                response = self.client.get("/records/contacts/", {"sort": column, "filter": "—"})
                ids = [contact.pk for contact in response.context["records"]]
                self.assertIn(self.contact.pk, ids)
                self.assertNotIn(missing.pk, ids)
                if column == "tags":
                    self.assertNotIn(dash.pk, ids)
                self.assertNotIn(archived.pk, ids)

        params = {"q": "Sam", "archived": "1", "sort": "-company"}
        descending = self.client.get("/records/contacts/", params)
        self.assertContains(descending, 'href="?q=Sam&amp;archived=1&amp;sort=company&amp;filter=%E2%80%94"')
        self.assertContains(descending, 'aria-label="Hide missing Company values and sort ascending"')
        filtered_params = {**params, "sort": "company", "filter": "—"}
        filtered = self.client.get("/records/contacts/", filtered_params)
        self.assertEqual([contact.pk for contact in filtered.context["records"]], [self.contact.pk, archived.pk])
        self.assertContains(filtered, 'aria-sort="ascending"')
        self.assertContains(filtered, 'class="muted contact-filter-indicator"')
        self.assertContains(filtered, 'href="?q=Sam&amp;archived=1&amp;sort=company"')
        self.assertContains(filtered, 'href="?q=Sam&amp;archived=1&amp;sort=location"')
        self.assertContains(filtered, '<input type="hidden" name="filter" value="—">', html=True)
        self.assertContains(filtered, 'aria-label="Show all and sort by Company ascending"')
        partial = self.client.get("/records/contacts/", filtered_params, HTTP_HX_REQUEST="true")
        self.assertEqual([contact.pk for contact in partial.context["records"]], [self.contact.pk, archived.pk])
        self.assertNotContains(partial, "<html")
        old_link = self.client.get("/records/contacts/", {**params, "filter": "—"})
        self.assertEqual([contact.pk for contact in old_link.context["records"]], [self.contact.pk, archived.pk])
        self.assertEqual(len(self.client.get("/records/contacts/", {**params, "sort": "company"}).context["records"]), 4)

    def test_contact_missing_filter_requires_valid_sort(self):
        for sort in ("", "-company__name"):
            with self.subTest(sort=sort):
                response = self.client.get("/records/contacts/", {"sort": sort, "filter": "—"})
                self.assertEqual(response.context["contact_filter"], "")
                self.assertNotContains(response, 'name="filter" value="—"')

    def test_invalid_contact_sort_is_ignored(self):
        response = self.client.get("/records/contacts/", {"sort": "company__name"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["sort"], "")
        self.assertNotContains(response, 'name="sort" value="company__name"')

    def test_bulk_archive_selected_contacts_and_keep_related_records(self):
        other = Contact.objects.create(first_name="Other")
        selected = Contact.objects.create(first_name="Selected")
        task = Task.objects.create(title="Follow up", owner=self.user, contact=self.contact)
        response = self.client.post(reverse("contact_bulk_action"), {
            "action": "archive", "contacts": [self.contact.pk, selected.pk],
        }, follow=True)
        self.assertContains(response, "Archived 2 contact")
        self.contact.refresh_from_db()
        other.refresh_from_db()
        selected.refresh_from_db()
        task.refresh_from_db()
        self.assertTrue(self.contact.archived)
        self.assertTrue(selected.archived)
        self.assertFalse(other.archived)
        self.assertEqual(task.contact_id, self.contact.pk)
        self.assertNotContains(response, "Sam Lee")
        self.assertContains(self.client.get("/records/contacts/", {"archived": "1"}), "Sam Lee")

    def test_bulk_contact_temperature_and_status_updates(self):
        selected = Contact.objects.create(first_name="Selected", status=Contact.Status.WORKING)
        other = Contact.objects.create(first_name="Other", status=Contact.Status.WORKING)
        url = reverse("contact_bulk_action")
        for field, value in [("temperature", Contact.Temperature.HOT), ("status", Contact.Status.QUALIFIED)]:
            with self.subTest(field=field):
                response = self.client.post(url, {
                    "action": field, field: value, "contacts": [self.contact.pk, selected.pk],
                }, follow=True)
                self.assertContains(response, f"Updated {field} for 2 contacts.")
                for contact in (self.contact, selected):
                    contact.refresh_from_db()
                    self.assertEqual(getattr(contact, field), value)
                other.refresh_from_db()
                self.assertNotEqual(getattr(other, field), value)

        selected.temperature = ""
        selected.save(update_fields=["temperature"])
        self.client.post(url, {
            "action": "status", "status": Contact.Status.NEW, "contacts": [selected.pk],
        })
        selected.refresh_from_db()
        self.assertEqual(selected.temperature, Contact.Temperature.COLD)

    def test_bulk_contact_updates_reject_invalid_values_and_selections(self):
        url = reverse("contact_bulk_action")
        for field in ("temperature", "status"):
            for value in ("", "invalid"):
                with self.subTest(field=field, value=value):
                    response = self.client.post(url, {
                        "action": field, field: value, "contacts": [self.contact.pk],
                    }, follow=True)
                    self.assertContains(response, f"Choose a valid contact {field}.")
            value = Contact.Temperature.HOT if field == "temperature" else Contact.Status.WORKING
            for ids in ([], [self.contact.pk, "invalid"], [self.contact.pk, 999999]):
                with self.subTest(field=field, ids=ids):
                    response = self.client.post(url, {
                        "action": field, field: value, "contacts": ids,
                    }, follow=True)
                    self.assertContains(response, 'role="alert"')
        self.contact.refresh_from_db()
        self.assertEqual(self.contact.temperature, Contact.Temperature.COLD)
        self.assertEqual(self.contact.status, Contact.Status.NEW)

    def test_bulk_contact_temperature_still_ages_for_old_new_contacts(self):
        Contact.objects.filter(pk=self.contact.pk).update(
            created_at=timezone.now() - timedelta(days=31),
            temperature=Contact.Temperature.HOT,
        )
        response = self.client.post(reverse("contact_bulk_action"), {
            "action": "temperature", "temperature": Contact.Temperature.COLD,
            "contacts": [self.contact.pk],
        }, follow=True)
        self.assertContains(response, "Updated temperature for 1 contact.")
        self.contact.refresh_from_db()
        self.assertEqual(self.contact.temperature, Contact.Temperature.FROZEN)

    def test_bulk_delete_requires_confirmation_and_describes_related_records(self):
        task = Task.objects.create(title="Follow up", owner=self.user, contact=self.contact)
        note = Note.objects.create(body="Note", author=self.user, contact=self.contact)
        attachment = Attachment.objects.create(
            title="File", file="attachments/test.txt", contact=self.contact, uploaded_by=self.user,
        )
        data = {"action": "delete", "contacts": [self.contact.pk]}
        response = self.client.post(reverse("contact_bulk_action"), data)
        self.assertContains(response, "Delete selected contacts?")
        self.assertContains(response, "linked note and attachment records")
        self.assertTrue(Contact.objects.filter(pk=self.contact.pk).exists())
        response = self.client.post(reverse("contact_bulk_action"), {**data, "confirm": "delete"}, follow=True)
        self.assertContains(response, "Deleted 1 contact")
        self.assertFalse(Contact.objects.filter(pk=self.contact.pk).exists())
        self.assertFalse(Note.objects.filter(pk=note.pk).exists())
        self.assertFalse(Attachment.objects.filter(pk=attachment.pk).exists())
        task.refresh_from_db()
        self.assertIsNone(task.contact)

    def test_bulk_contact_permissions_validation_and_partial_results(self):
        url = reverse("contact_bulk_action")
        editor = get_user_model().objects.create_user("editor")
        editor.user_permissions.add(Permission.objects.get(codename="change_contact"))
        self.client.force_login(editor)
        response = self.client.get("/records/contacts/")
        self.assertContains(response, "Select contacts")
        self.assertContains(response, 'class="toggle toggle-sm toggle-primary"')
        self.assertContains(response, 'class="checkbox checkbox-sm checkbox-primary"')
        self.assertContains(response, 'value="archive"')
        self.assertContains(response, "Modify Temperature")
        self.assertContains(response, "Modify Status")
        for value, label in Contact.Temperature.choices + Contact.Status.choices:
            self.assertContains(response, f'value="{value}">{label}</option>')
        self.assertNotContains(response, 'value="delete"')
        partial = self.client.get("/records/contacts/", {"q": "Sam"}, HTTP_HX_REQUEST="true")
        self.assertContains(partial, f'aria-label="Select {self.contact}"')
        self.assertEqual(self.client.post(url, {"action": "delete", "contacts": [self.contact.pk]}).status_code, 403)
        for data in [
            {"action": "archive"},
            {"action": "archive", "contacts": [self.contact.pk, "not-an-id"]},
            {"action": "archive", "contacts": [self.contact.pk, 999999]},
            {"action": "archive", "contacts": ["999999999999999999999"]},
            {"action": "invalid", "contacts": [self.contact.pk]},
        ]:
            response = self.client.post(url, data, follow=True)
            self.assertContains(response, 'role="alert"')
            self.contact.refresh_from_db()
            self.assertFalse(self.contact.archived)
        self.assertEqual(self.client.get(url).status_code, 405)
        deleter = get_user_model().objects.create_user("deleter")
        deleter.user_permissions.add(Permission.objects.get(codename="delete_contact"))
        self.client.force_login(deleter)
        response = self.client.get("/records/contacts/")
        self.assertContains(response, 'value="delete"')
        self.assertNotContains(response, 'value="archive"')
        self.assertNotContains(response, "Modify Temperature")
        self.assertNotContains(response, "Modify Status")
        for field, value in (("temperature", Contact.Temperature.HOT), ("status", Contact.Status.WORKING)):
            self.assertEqual(self.client.post(url, {
                "action": field, field: value, "contacts": [self.contact.pk],
            }).status_code, 403)
        self.assertEqual(self.client.post(url, {"action": "archive", "contacts": [self.contact.pk]}).status_code, 403)
        viewer = get_user_model().objects.create_user("viewer")
        self.client.force_login(viewer)
        self.assertNotContains(self.client.get("/records/contacts/"), "Select contacts")
        self.assertEqual(self.client.post(url, {"action": "archive", "contacts": [self.contact.pk]}).status_code, 403)

    def test_bulk_archive_selected_companies_and_keep_related_records(self):
        other = Company.objects.create(name="Other company")
        task = Task.objects.create(title="Follow up", owner=self.user, company=self.company)
        response = self.client.post(reverse("company_bulk_action"), {
            "action": "archive", "companies": [self.company.pk],
        }, follow=True)
        self.assertContains(response, "Archived 1 company")
        self.company.refresh_from_db()
        other.refresh_from_db()
        task.refresh_from_db()
        self.assertTrue(self.company.archived)
        self.assertFalse(other.archived)
        self.assertEqual(task.company_id, self.company.pk)
        self.assertNotContains(response, "Acorn")
        self.assertContains(self.client.get("/records/companies/", {"archived": "1"}), "Acorn")

    def test_bulk_company_delete_requires_confirmation_and_describes_related_records(self):
        note = Note.objects.create(body="Company note", author=self.user, company=self.company)
        attachment = Attachment.objects.create(
            title="Company file", file="attachments/test.txt", company=self.company, uploaded_by=self.user,
        )
        task = Task.objects.create(title="Follow up", owner=self.user, company=self.company)
        data = {"action": "delete", "companies": [self.company.pk]}
        response = self.client.post(reverse("company_bulk_action"), data)
        self.assertContains(response, "Delete selected companies?")
        self.assertContains(response, "linked note and attachment records")
        self.assertTrue(Company.objects.filter(pk=self.company.pk).exists())
        response = self.client.post(reverse("company_bulk_action"), {**data, "confirm": "delete"}, follow=True)
        self.assertContains(response, "Deleted 1 company")
        self.assertFalse(Company.objects.filter(pk=self.company.pk).exists())
        self.assertFalse(Note.objects.filter(pk=note.pk).exists())
        self.assertFalse(Attachment.objects.filter(pk=attachment.pk).exists())
        self.contact.refresh_from_db()
        task.refresh_from_db()
        self.assertIsNone(self.contact.company)
        self.assertIsNone(task.company)

    def test_bulk_company_controls_follow_permissions(self):
        editor = get_user_model().objects.create_user("company_editor")
        editor.user_permissions.add(Permission.objects.get(codename="change_company"))
        self.client.force_login(editor)
        response = self.client.get("/records/companies/")
        self.assertContains(response, "Select companies")
        self.assertContains(response, 'name="companies"')
        self.assertContains(response, 'value="archive"')
        self.assertNotContains(response, 'value="delete"')
        self.assertEqual(self.client.post(reverse("company_bulk_action"), {
            "action": "delete", "companies": [self.company.pk],
        }).status_code, 403)
        viewer = get_user_model().objects.create_user("company_viewer")
        self.client.force_login(viewer)
        self.assertNotContains(self.client.get("/records/companies/"), "Select companies")
        self.assertEqual(self.client.post(reverse("company_bulk_action"), {
            "action": "archive", "companies": [self.company.pk],
        }).status_code, 403)

    def test_bulk_deal_delete_requires_confirmation_and_preserves_unlinked_records(self):
        stage = Stage.objects.get(name="New")
        deal = Deal.objects.create(name="Opportunity", company=self.company, contact=self.contact, stage=stage, owner=self.user)
        task = Task.objects.create(title="Follow up", owner=self.user, deal=deal)
        note = Note.objects.create(body="Deal note", author=self.user, deal=deal)
        attachment = Attachment.objects.create(
            title="Deal file", file="attachments/test.txt", deal=deal, uploaded_by=self.user,
        )
        document = SalesDocument.objects.create(
            kind=SalesDocument.Kind.QUOTE, number="DEAL-BULK-1", deal=deal,
        )
        data = {"action": "delete", "deals": [deal.pk]}
        response = self.client.post(reverse("deal_bulk_action"), data)
        self.assertContains(response, "Delete selected deals?")
        self.assertContains(response, "linked note and attachment records")
        self.assertTrue(Deal.objects.filter(pk=deal.pk).exists())
        response = self.client.post(reverse("deal_bulk_action"), {**data, "confirm": "delete"}, follow=True)
        self.assertContains(response, "Deleted 1 deal.")
        self.assertFalse(Deal.objects.filter(pk=deal.pk).exists())
        self.assertFalse(Note.objects.filter(pk=note.pk).exists())
        self.assertFalse(Attachment.objects.filter(pk=attachment.pk).exists())
        task.refresh_from_db()
        document.refresh_from_db()
        self.assertIsNone(task.deal)
        self.assertIsNone(document.deal)
        self.assertTrue(Company.objects.filter(pk=self.company.pk).exists())
        self.assertTrue(Contact.objects.filter(pk=self.contact.pk).exists())

    def test_bulk_archive_deals_preserves_relations_and_excludes_active_pipeline(self):
        stage = Stage.objects.get(name="New")
        deal = Deal.objects.create(
            name="Archived opportunity", company=self.company, contact=self.contact,
            stage=stage, owner=self.user, value="100", currency="EUR",
        )
        other = Deal.objects.create(name="Other opportunity", stage=stage, owner=self.user)
        task = Task.objects.create(title="Follow up", owner=self.user, deal=deal)
        note = Note.objects.create(body="Keep this note", author=self.user, deal=deal)
        editor = get_user_model().objects.create_user("deal_editor")
        editor.user_permissions.add(Permission.objects.get(codename="change_deal"))
        self.client.force_login(editor)
        response = self.client.get("/records/deals/")
        self.assertContains(response, "Select deals")
        self.assertContains(response, 'value="archive"')
        self.assertNotContains(response, 'value="delete"')
        response = self.client.post(reverse("deal_bulk_action"), {
            "action": "archive", "deals": [deal.pk],
        }, follow=True)
        self.assertContains(response, "Archived 1 deal.")
        self.assertNotContains(response, "Archived opportunity")
        deal.refresh_from_db()
        other.refresh_from_db()
        task.refresh_from_db()
        self.assertTrue(deal.archived)
        self.assertFalse(other.archived)
        self.assertEqual(task.deal_id, deal.pk)
        self.assertTrue(Note.objects.filter(pk=note.pk).exists())
        self.assertContains(self.client.get("/records/deals/", {"archived": "1"}), "Archived opportunity")
        self.assertNotContains(self.client.get("/records/contacts/%s/" % self.contact.pk), "Archived opportunity")
        self.assertEqual(self.client.get("/").context["deal_count"], 1)
        self.assertContains(self.client.get(f"/records/deals/{deal.pk}/edit/"), 'name="archived"')
        self.assertEqual(self.client.post(reverse("deal_bulk_action"), {
            "action": "delete", "deals": [deal.pk],
        }).status_code, 403)

    def test_bulk_deal_controls_require_delete_permission(self):
        stage = Stage.objects.get(name="New")
        deal = Deal.objects.create(name="Opportunity", company=self.company, stage=stage, owner=self.user)
        deleter = get_user_model().objects.create_user("deal_deleter")
        deleter.user_permissions.add(Permission.objects.get(codename="delete_deal"))
        self.client.force_login(deleter)
        response = self.client.get("/records/deals/")
        self.assertContains(response, "Select deals")
        self.assertContains(response, 'name="deals"')
        self.assertContains(response, 'value="delete"')
        self.assertNotContains(response, 'value="archive"')
        self.assertEqual(self.client.post(reverse("deal_bulk_action"), {
            "action": "archive", "deals": [deal.pk],
        }).status_code, 403)
        partial = self.client.get("/records/deals/", HTTP_HX_REQUEST="true")
        self.assertContains(partial, f'aria-label="Select {deal}"')
        self.assertEqual(self.client.post(reverse("deal_bulk_action"), {
            "action": "delete", "deals": [999999],
        }).status_code, 302)
        viewer = get_user_model().objects.create_user("deal_viewer")
        self.client.force_login(viewer)
        self.assertNotContains(self.client.get("/records/deals/"), "Select deals")
        self.assertEqual(self.client.post(reverse("deal_bulk_action"), {
            "action": "delete", "deals": [999999],
        }).status_code, 403)

    def test_bulk_deal_stage_actions_update_selected_deals(self):
        new = Stage.objects.get(name="New")
        selected = [
            Deal.objects.create(name=name, stage=new, owner=self.user)
            for name in ("First opportunity", "Second opportunity")
        ]
        untouched = Deal.objects.create(name="Untouched opportunity", stage=new, owner=self.user)
        custom = Stage.objects.create(name="Negotiation", position=35)
        editor = get_user_model().objects.create_user("stage_editor")
        editor.user_permissions.add(Permission.objects.get(codename="change_deal"))
        self.client.force_login(editor)
        response = self.client.get("/records/deals/")
        for stage in Stage.objects.all():
            self.assertContains(response, f'<option value="stage:{stage.pk}">Move to {stage}</option>')
        for stage in [Stage.objects.get(name=name) for name in ("Qualified", "Proposal", "Won", "Lost", "New")] + [custom]:
            with self.subTest(stage=stage.name):
                response = self.client.post(reverse("deal_bulk_action"), {
                    "action": f"stage:{stage.pk}", "deals": [deal.pk for deal in selected],
                }, follow=True)
                self.assertContains(response, f"Moved 2 deals to {stage}.")
                for deal in selected:
                    deal.refresh_from_db()
                    self.assertEqual(deal.stage_id, stage.pk)
                untouched.refresh_from_db()
                self.assertEqual(untouched.stage_id, new.pk)

        for action in ("stage", "stage:", "stage:invalid", "stage:999999", "stage:999999999999999999999"):
            with self.subTest(action=action):
                response = self.client.post(reverse("deal_bulk_action"), {
                    "action": action, "deals": [selected[0].pk],
                }, follow=True)
                self.assertContains(response, 'role="alert"')
                selected[0].refresh_from_db()
                self.assertEqual(selected[0].stage_id, custom.pk)

        deleter = get_user_model().objects.create_user("stage_deleter")
        deleter.user_permissions.add(Permission.objects.get(codename="delete_deal"))
        self.client.force_login(deleter)
        self.assertNotContains(self.client.get("/records/deals/"), f'value="stage:{custom.pk}"')
        self.assertEqual(self.client.post(reverse("deal_bulk_action"), {
            "action": f"stage:{custom.pk}", "deals": [untouched.pk],
        }).status_code, 403)

    def test_funding_opportunity_list_detail_and_bulk_actions(self):
        opportunity = FundingOpportunity.objects.create(
            title="Community grant", description="Local funding", owner=self.user,
        )
        response = self.client.get("/records/funding/")
        self.assertContains(response, "Funding opportunities")
        self.assertContains(response, "Community grant")
        detail = self.client.get(f"/records/funding/{opportunity.pk}/")
        self.assertContains(detail, "Community grant")
        self.assertContains(detail, "Local funding")

        response = self.client.post(reverse("funding_bulk_action"), {
            "action": "complete",
            "funding": [opportunity.pk],
        }, follow=True)
        self.assertContains(response, "Marked 1 funding opportunity completed.")
        opportunity.refresh_from_db()
        self.assertTrue(opportunity.completed)

        response = self.client.post(reverse("funding_bulk_action"), {
            "action": "archive",
            "funding": [opportunity.pk],
        }, follow=True)
        self.assertContains(response, "Archived 1 funding opportunity.")
        opportunity.refresh_from_db()
        self.assertTrue(opportunity.archived)

    def test_funding_start_date_and_call_website(self):
        create_url = reverse("resource_create", args=["funding"])
        data = {
            "title": "Grant", "owner": self.user.pk, "priority": "normal", "type": "unknown",
            "status": "open", "start_date": "2027-03-15", "call_website": "https://example.com/grants",
        }
        response = self.client.post(create_url, data)
        opportunity = FundingOpportunity.objects.get(title="Grant")
        detail_url = reverse("resource_detail", args=["funding", opportunity.pk])
        self.assertRedirects(response, detail_url)
        self.assertEqual(opportunity.start_date, date(2027, 3, 15))
        page = self.client.get(detail_url)
        self.assertContains(page, "Mar 15, 2027")
        self.assertContains(page, '<a class="text-link" href="https://example.com/grants">https://example.com/grants</a>', html=True)
        edit_url = reverse("resource_edit", args=["funding", opportunity.pk])
        page = self.client.get(edit_url)
        self.assertContains(page, 'type="date" name="start_date" value="2027-03-15"')
        self.assertContains(page, 'value="https://example.com/grants"')
        invalid = self.client.post(edit_url, {**data, "call_website": "javascript:alert(1)"})
        self.assertContains(invalid, "Enter a valid URL.")
        opportunity.refresh_from_db()
        self.assertEqual(opportunity.call_website, "https://example.com/grants")
        self.client.post(edit_url, {**data, "start_date": "", "call_website": ""})
        opportunity.refresh_from_db()
        self.assertIsNone(opportunity.start_date)
        self.assertEqual(opportunity.call_website, "")

    def test_funding_deal_value_and_status_dropdown(self):
        deal = Deal.objects.create(name="Related deal", stage=Stage.objects.get(name="New"),
                                   owner=self.user, value="1234.50", currency="EUR")
        funding = FundingOpportunity.objects.create(title="Grant", owner=self.user, deal=deal)
        url = reverse("resource_detail", args=["funding", funding.pk])
        page = self.client.get(url)
        self.assertContains(page, reverse("resource_detail", args=["deals", deal.pk]))
        self.assertContains(page, "EUR 1,234.50")
        status_editor = self.client.get(reverse("funding_inline_field", args=[funding.pk, "status"]))
        for value, label in FundingOpportunity.Status.choices:
            self.assertContains(status_editor, f'value="{value}"')
            self.assertContains(status_editor, f">{label}</option>")
        for status in FundingOpportunity.Status.values:
            with self.subTest(status=status):
                response = self.client.post(reverse("funding_status", args=[funding.pk]), {"status": status})
                self.assertRedirects(response, url)
                funding.refresh_from_db()
                self.assertEqual(funding.status, status)
                self.assertEqual(funding.completed, status in FundingOpportunity.COMPLETED_STATUSES)
        invalid = self.client.post(reverse("funding_status", args=[funding.pk]), {"status": "invalid"}, follow=True)
        self.assertContains(invalid, "Choose a valid funding status.")
        funding.refresh_from_db()
        self.assertEqual(funding.status, FundingOpportunity.Status.LOST)
        funding_link = f'href="{url}">Grant</a>'
        self.assertContains(self.client.get("/records/funding/", {"status": "lost"}), funding_link)
        self.assertNotContains(self.client.get("/records/funding/", {"status": "won"}), funding_link)
        deal.value = 0
        deal.save(update_fields=["value"])
        self.assertContains(self.client.get(url), "EUR 0.00")
        funding.deal = None
        funding.save(update_fields=["deal"])
        self.assertNotContains(self.client.get(url), "Deal value")

        viewer = get_user_model().objects.create_user("funding_status_viewer")
        self.client.force_login(viewer)
        self.assertContains(self.client.get(url), "Lost")
        self.assertNotContains(self.client.get(url), reverse("funding_status", args=[funding.pk]))
        self.assertEqual(self.client.post(reverse("funding_status", args=[funding.pk]), {"status": "open"}).status_code, 403)

    def test_existing_completed_funding_migrates_to_closed(self):
        open_funding = FundingOpportunity.objects.create(title="Open", owner=self.user)
        done = FundingOpportunity.objects.create(title="Done", owner=self.user)
        FundingOpportunity.objects.filter(pk=done.pk).update(completed=True)
        migration = import_module("crm.migrations.0026_fundingopportunity_status")
        migration.migrate_completed_status(apps, SimpleNamespace(connection=connection))
        done.refresh_from_db()
        open_funding.refresh_from_db()
        self.assertEqual(done.status, FundingOpportunity.Status.CLOSED)
        self.assertEqual(open_funding.status, FundingOpportunity.Status.OPEN)

    def test_funding_inline_edit_details_and_dependent_sections(self):
        funding = FundingOpportunity.objects.create(title="Grant", owner=self.user)
        other_contact = Contact.objects.create(first_name="Taylor", email="taylor@example.com")
        deal = Deal.objects.create(
            name="Linked deal", stage=Stage.objects.get(name="New"), owner=self.user,
            currency="EUR", value="1200.00",
        )
        values = {
            "contact": str(other_contact.pk), "owner": str(self.user.pk), "deal": str(deal.pk),
            "start_date": "2027-03-15", "call_website": "https://example.com/call",
            "due_at": "2027-03-20T14:30", "remind_at": "2027-03-18T10:00",
            "priority": "high", "status": "won", "description": "Funding description",
        }
        page = self.client.get(reverse("resource_detail", args=["funding", funding.pk]))
        for field_name, value in values.items():
            with self.subTest(field=field_name):
                url = reverse("funding_inline_field", args=[funding.pk, field_name])
                self.assertContains(page, f'id="funding-field-{field_name}"')
                self.assertContains(page, f'hx-get="{url}"')
                editor = self.client.get(url)
                self.assertContains(editor, f'name="{field_name}"')
                self.assertContains(editor, 'name="csrfmiddlewaretoken"')
                self.assertContains(editor, "?display=1")
                response = self.client.post(url, {field_name: value, "title": "Tampered"})
                self.assertContains(response, f'id="funding-field-{field_name}"')
                funding.refresh_from_db()
                self.assertEqual(funding.title, "Grant")
                if field_name in ("contact", "owner", "deal"):
                    self.assertEqual(str(getattr(funding, f"{field_name}_id")), value)
                elif field_name in ("due_at", "remind_at"):
                    self.assertEqual(timezone.localtime(getattr(funding, field_name)).strftime("%Y-%m-%dT%H:%M"), value)
                else:
                    self.assertEqual(str(getattr(funding, field_name)), value)
                if field_name == "contact":
                    self.assertContains(response, f'?funding={funding.pk}&amp;contact={other_contact.pk}')
                if field_name == "deal":
                    self.assertContains(response, 'id="funding-deal-value" hx-swap-oob="outerHTML"')
                    self.assertContains(response, "EUR 1,200.00")
                if field_name == "status":
                    self.assertTrue(funding.completed)
                    self.assertContains(response, 'id="funding-completion-action" hx-swap-oob="outerHTML"')
                    self.assertContains(response, "Reopen opportunity")
                self.assertContains(self.client.get(url, {"display": "1"}), f'id="funding-field-{field_name}"')
        response = self.client.post(reverse("funding_inline_field", args=[funding.pk, "deal"]), {"deal": ""})
        self.assertContains(response, 'id="funding-deal-value" hx-swap-oob="outerHTML"')
        self.assertNotContains(response, "Deal value")

    def test_funding_inline_validation_reminder_and_permissions(self):
        now = timezone.now().replace(second=0, microsecond=0)
        funding = FundingOpportunity.objects.create(title="Grant", owner=self.user, remind_at=now, reminded_at=now)
        website_url = reverse("funding_inline_field", args=[funding.pk, "call_website"])
        self.assertContains(self.client.post(website_url, {"call_website": "javascript:alert(1)"}), "Enter a valid URL.")
        self.assertContains(self.client.post(website_url, {}), "Submit a value for this field.")
        status_url = reverse("funding_inline_field", args=[funding.pk, "status"])
        self.assertContains(self.client.post(status_url, {"status": "invalid"}), "Select a valid choice")
        deal_url = reverse("funding_inline_field", args=[funding.pk, "deal"])
        self.assertContains(self.client.post(deal_url, {"deal": "999999"}), "Select a valid choice")
        funding.refresh_from_db()
        self.assertEqual(funding.status, FundingOpportunity.Status.OPEN)
        self.assertIsNone(funding.deal)
        self.assertEqual(self.client.get(reverse("funding_inline_field", args=[funding.pk, "archived"])).status_code, 404)
        self.assertEqual(self.client.post(reverse("funding_inline_field", args=[funding.pk, "completed"]), {"completed": "true"}).status_code, 404)
        reminder_url = reverse("funding_inline_field", args=[funding.pk, "remind_at"])
        self.client.post(reminder_url, {"remind_at": timezone.localtime(now).strftime("%Y-%m-%dT%H:%M")})
        funding.refresh_from_db()
        self.assertIsNotNone(funding.reminded_at)
        self.client.post(reminder_url, {"remind_at": ""})
        funding.refresh_from_db()
        self.assertIsNone(funding.remind_at)
        self.assertIsNone(funding.reminded_at)

        viewer = get_user_model().objects.create_user("funding_inline_viewer")
        self.client.force_login(viewer)
        page = self.client.get(reverse("resource_detail", args=["funding", funding.pk]))
        self.assertNotContains(page, 'aria-keyshortcuts="Enter Space"')
        self.assertEqual(self.client.get(website_url).status_code, 403)
        self.assertEqual(self.client.post(website_url, {"call_website": "https://example.com"}).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(website_url, HTTP_HX_REQUEST="true").status_code, 401)
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.user)
        self.assertEqual(csrf_client.post(website_url, {"call_website": "https://example.com"}).status_code, 403)

    def test_funding_type_inline_choices_and_validation(self):
        funding = FundingOpportunity.objects.create(title="Grant", owner=self.user)
        self.assertEqual(funding.type, FundingOpportunity.Type.UNKNOWN)
        detail = self.client.get(reverse("resource_detail", args=["funding", funding.pk]))
        url = reverse("funding_inline_field", args=[funding.pk, "type"])
        self.assertContains(detail, f'hx-get="{url}"')
        self.assertContains(detail, "Unknown")
        editor = self.client.get(url)
        for value, label in FundingOpportunity.Type.choices:
            self.assertContains(editor, f'<option value="{value}"')
            self.assertContains(editor, f">{label}</option>")
            response = self.client.post(url, {"type": value})
            self.assertContains(response, f">{label}</div>")
            funding.refresh_from_db()
            self.assertEqual(funding.type, value)
        response = self.client.post(url, {"type": "invalid"})
        self.assertContains(response, "Select a valid choice")
        funding.refresh_from_db()
        self.assertEqual(funding.type, FundingOpportunity.Type.UNKNOWN)

    def test_funding_contact_and_isolated_notes(self):
        opportunity = FundingOpportunity.objects.create(title="Grant", owner=self.user, contact=self.contact)
        other = FundingOpportunity.objects.create(title="Other grant", owner=self.user, contact=self.contact)
        Note.objects.create(body="Other opportunity note", author=self.user, funding=other)
        Note.objects.create(body="Contact note only", author=self.user, contact=self.contact)
        page = self.client.get(reverse("resource_list", args=["funding"]))
        self.assertContains(page, "Grants and Investments")
        self.assertContains(self.client.get(reverse("resource_list", args=["tasks"])), "Workspace")

        detail_url = reverse("resource_detail", args=["funding", opportunity.pk])
        response = self.client.get(detail_url)
        self.assertContains(response, reverse("resource_detail", args=["contacts", self.contact.pk]))
        self.assertContains(response, f'?funding={opportunity.pk}&amp;contact={self.contact.pk}')
        self.assertContains(response, (
            f'<div style="text-align:right"><a class="text-link" '
            f'href="{reverse("resource_detail", args=["contacts", self.contact.pk])}">Sam Lee</a>'
            f'<div style="margin-top:8px"><a class="btn btn-primary btn-sm" '
            f'href="{reverse("email_compose")}?funding={opportunity.pk}&amp;contact={self.contact.pk}">'
            'Write email</a></div></div>'
        ), html=True)
        self.assertContains(response, "Notes &amp; activity")
        self.assertNotContains(response, "Other opportunity note")
        self.assertNotContains(response, "Contact note only")
        no_contact = FundingOpportunity.objects.create(title="No contact", owner=self.user)
        no_contact_page = self.client.get(reverse("resource_detail", args=["funding", no_contact.pk]))
        self.assertNotContains(no_contact_page, "Write email")
        response = self.client.post(reverse("add_note", args=["funding", opportunity.pk]), {
            "body": "Grant discussion",
        })
        self.assertRedirects(response, detail_url)
        self.assertTrue(Note.objects.filter(funding=opportunity, author=self.user, body="Grant discussion").exists())
        self.assertContains(self.client.get(detail_url), "Grant discussion")
        self.assertNotContains(self.client.get(reverse("resource_detail", args=["funding", other.pk])), "Grant discussion")

        viewer = get_user_model().objects.create_user("funding_viewer")
        self.client.force_login(viewer)
        self.assertNotContains(self.client.get(detail_url), "Write email")
        self.assertEqual(self.client.post(reverse("add_note", args=["funding", opportunity.pk]), {"body": "No"}).status_code, 403)

    @patch("crm.views.mailbox.send")
    def test_funding_email_links_only_to_that_opportunity(self, send):
        opportunity = FundingOpportunity.objects.create(title="Grant", owner=self.user, contact=self.contact)
        other = FundingOpportunity.objects.create(title="Other grant", owner=self.user, contact=self.contact)
        self.contact.archived = True
        self.contact.save(update_fields=["archived"])
        url = f"{reverse('email_compose')}?funding={opportunity.pk}&contact={self.contact.pk}"
        page = self.client.get(url)
        self.assertContains(page, f'name="funding" value="{opportunity.pk}"')
        self.assertContains(page, self.contact.email)
        template = EmailTemplate.objects.create(name="Funding", subject="Hi {first_name}", body="Hello")
        page = self.client.get(reverse("email_compose"), {
            "funding": opportunity.pk, "contact": self.contact.pk, "template": template.pk,
        })
        self.assertContains(page, "Hi Sam")
        response = self.client.post(url, {
            "contact": self.contact.pk, "recipient": self.contact.email, "subject": "Grant email", "body": "Details",
        })
        self.assertRedirects(response, reverse("outlook_inbox"))
        send.assert_called_once_with(self.user, self.contact.email, "Grant email", "Details")
        activity = EmailActivity.objects.get(subject="Grant email")
        self.assertEqual(activity.funding, opportunity)
        self.assertContains(self.client.get(reverse("resource_detail", args=["funding", opportunity.pk])), "Grant email")
        self.assertNotContains(self.client.get(reverse("resource_detail", args=["funding", other.pk])), "Grant email")
        self.assertContains(self.client.get(reverse("resource_detail", args=["contacts", self.contact.pk])), "Grant email")

        note = Note.objects.create(body="To remove", author=self.user, funding=opportunity)
        opportunity.delete()
        self.assertFalse(Note.objects.filter(pk=note.pk).exists())
        activity.refresh_from_db()
        self.assertIsNone(activity.funding)
        self.assertEqual(activity.contact, self.contact)

    @patch("crm.views.mailbox.send", side_effect=mailbox.MailError("Unable to send"))
    def test_funding_email_failure_keeps_context_without_activity(self, send):
        funding = FundingOpportunity.objects.create(title="Grant", owner=self.user, contact=self.contact)
        url = f"{reverse('email_compose')}?funding={funding.pk}&contact={self.contact.pk}"
        response = self.client.post(url, {
            "contact": self.contact.pk, "recipient": self.contact.email, "subject": "Grant", "body": "Draft",
        })
        self.assertContains(response, "Unable to send")
        self.assertContains(response, "Draft")
        self.assertContains(response, f'name="funding" value="{funding.pk}"')
        self.assertFalse(EmailActivity.objects.filter(funding=funding).exists())

    def test_task_list_shows_contact_between_task_and_owner(self):
        Task.objects.create(title="Contact follow-up", owner=self.user, contact=self.contact)
        Task.objects.create(title="Unrelated task", owner=self.user)
        contact_url = reverse("resource_detail", args=["contacts", self.contact.pk])
        for headers in ({}, {"HTTP_HX_REQUEST": "true"}):
            with self.subTest(headers=headers):
                response = self.client.get("/records/tasks/", **headers)
                self.assertContains(response, 'aria-label="Sort by Task ascending">Task')
                self.assertContains(response, 'aria-label="Sort by Contact ascending">Contact')
                self.assertContains(response, 'aria-label="Sort by Owner ascending">Owner')
                self.assertContains(response, f'<td><a class="text-link" href="{contact_url}">Sam Lee</a></td>', html=True)
                self.assertContains(response, "<td>—</td><td>alex</td>", html=True)

    def test_task_list_sorting_and_status_badges(self):
        other_contact = Contact.objects.create(first_name="Amy")
        other_owner = get_user_model().objects.create_user("zulu")
        later = Task.objects.create(
            title="Zulu task", owner=other_owner, contact=self.contact, due_at=datetime(2026, 2, 1, tzinfo=datetime_timezone.utc),
            priority=Task.Priority.HIGH, completed=True,
        )
        earlier = Task.objects.create(
            title="Alpha task", owner=self.user, contact=other_contact, due_at=datetime(2026, 1, 1, tzinfo=datetime_timezone.utc),
            priority=Task.Priority.LOW,
        )

        for column in ("title", "contact", "owner", "due", "priority", "status"):
            ascending = [later.pk, earlier.pk] if column == "priority" else [earlier.pk, later.pk]
            for sort, expected in ((column, ascending), (f"-{column}", list(reversed(ascending)))):
                with self.subTest(sort=sort):
                    response = self.client.get("/records/tasks/", {"sort": sort})
                    self.assertEqual([task.pk for task in response.context["records"]], expected)
                    self.assertContains(response, f'aria-sort="{"descending" if sort.startswith("-") else "ascending"}"')

        response = self.client.get("/records/tasks/", {"q": "task", "status": "open", "sort": "title"})
        self.assertContains(response, 'href="?q=task&amp;status=open&amp;sort=-title"')
        self.assertContains(response, '<input type="hidden" name="sort" value="title">', html=True)
        self.assertContains(response, '<span class="badge badge-xs task-status"><span aria-hidden="true">🔵</span> Open</span>', html=True)
        self.assertContains(self.client.get("/records/tasks/", {"status": "completed"}), '<span class="badge badge-xs task-status"><span aria-hidden="true">🟢</span> Done</span>', html=True)

    def test_empty_task_list_spans_all_columns(self):
        self.assertContains(self.client.get("/records/tasks/"), '<td colspan="7">')
        viewer = get_user_model().objects.create_user("empty_task_viewer")
        self.client.force_login(viewer)
        self.assertContains(self.client.get("/records/tasks/"), '<td colspan="6">')

    def test_bulk_task_archive_complete_and_delete(self):
        archived_task = Task.objects.create(title="Archived task", owner=self.user)
        task_to_complete = Task.objects.create(title="Complete task", owner=self.user)
        second_task_to_complete = Task.objects.create(title="Second complete task", owner=self.user)
        untouched_task = Task.objects.create(title="Untouched task", owner=self.user)
        task_to_delete = Task.objects.create(title="Delete task", owner=self.user)

        response = self.client.post(reverse("task_bulk_action"), {
            "action": "archive", "tasks": [archived_task.pk],
        }, follow=True)
        self.assertContains(response, "Archived 1 task.")
        archived_task.refresh_from_db()
        self.assertTrue(archived_task.archived)
        self.assertNotContains(self.client.get("/records/tasks/"), "Archived task")
        self.assertContains(self.client.get("/records/tasks/", {"archived": "1"}), "Archived task")
        self.assertNotContains(self.client.get("/"), "Archived task")

        response = self.client.post(reverse("task_bulk_action"), {
            "action": "complete", "tasks": [task_to_complete.pk, second_task_to_complete.pk],
        }, follow=True)
        self.assertContains(response, "Marked 2 tasks completed.")
        task_to_complete.refresh_from_db()
        second_task_to_complete.refresh_from_db()
        untouched_task.refresh_from_db()
        self.assertTrue(task_to_complete.completed)
        self.assertTrue(second_task_to_complete.completed)
        self.assertFalse(untouched_task.completed)

        data = {"action": "delete", "tasks": [task_to_delete.pk]}
        response = self.client.post(reverse("task_bulk_action"), data)
        self.assertContains(response, "Delete selected tasks?")
        self.assertTrue(Task.objects.filter(pk=task_to_delete.pk).exists())
        response = self.client.post(reverse("task_bulk_action"), {**data, "confirm": "delete"}, follow=True)
        self.assertContains(response, "Deleted 1 task.")
        self.assertFalse(Task.objects.filter(pk=task_to_delete.pk).exists())

    def test_bulk_task_controls_follow_permissions(self):
        task = Task.objects.create(title="Permission task", owner=self.user)
        editor = get_user_model().objects.create_user("task_editor")
        editor.user_permissions.add(Permission.objects.get(codename="change_task"))
        self.client.force_login(editor)
        response = self.client.get("/records/tasks/")
        self.assertContains(response, "Select tasks")
        self.assertContains(response, 'value="archive"')
        self.assertContains(response, 'value="complete"')
        self.assertNotContains(response, 'value="delete"')
        self.assertEqual(self.client.post(reverse("task_bulk_action"), {
            "action": "delete", "tasks": [task.pk],
        }).status_code, 403)

        deleter = get_user_model().objects.create_user("task_deleter")
        deleter.user_permissions.add(Permission.objects.get(codename="delete_task"))
        self.client.force_login(deleter)
        response = self.client.get("/records/tasks/")
        self.assertContains(response, 'value="delete"')
        self.assertNotContains(response, 'value="archive"')
        self.assertNotContains(response, 'value="complete"')
        self.assertEqual(self.client.post(reverse("task_bulk_action"), {
            "action": "complete", "tasks": [task.pk],
        }).status_code, 403)

        viewer = get_user_model().objects.create_user("task_viewer")
        self.client.force_login(viewer)
        self.assertNotContains(self.client.get("/records/tasks/"), "Select tasks")

    def test_owner_and_date_filters(self):
        stage = Stage.objects.get(name="New")
        Deal.objects.create(name="Relevant", stage=stage, owner=self.user, expected_close="2026-03-15")
        Deal.objects.create(name="Later", stage=stage, owner=self.user, expected_close="2027-03-15")
        response = self.client.get("/records/deals/", {"owner": self.user.pk, "date_to": "2026-12-31"})
        self.assertContains(response, "Relevant")
        self.assertNotContains(response, "Later")
        response = self.client.get("/records/deals/", {"date_from": "2027-01-01", "date_to": "2026-01-01"})
        self.assertContains(response, "start date must be before")

    def test_email_template_body_uses_full_form_width(self):
        template = EmailTemplate.objects.create(name="Greeting", subject="Hello", body="Hi")
        for url in (
            reverse("resource_create", args=["templates"]),
            reverse("resource_edit", args=["templates", template.pk]),
        ):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertContains(response, 'class="form-grid email-template-grid"')
                self.assertContains(response, 'class="field email-template-body"')
                self.assertContains(response, 'name="body"')
        self.assertNotContains(self.client.get(reverse("resource_create", args=["contacts"])), "email-template-grid")

    def test_contact_and_note_workflow(self):
        response = self.client.post("/records/contacts/new/", {
            "first_name": "Taylor", "last_name": "Kim", "company": self.company.pk,
            "email": "taylor@example.com", "phone": "", "job_title": "",
            "original_source": "organic_search", "status": "qualified", "temperature": "hot", "tags": "",
        })
        self.assertEqual(response.status_code, 302)
        contact = Contact.objects.get(email="taylor@example.com")
        self.assertEqual(contact.original_source, "organic_search")
        self.assertEqual(contact.status, "qualified")
        self.assertEqual(contact.status_description, "Fit and business relevance have been confirmed")
        self.assertEqual(contact.temperature, "hot")
        page = self.client.get(response.url)
        self.assertContains(page, "Organic search")
        self.assertContains(page, "🔥 Hot")
        self.assertContains(page, "Saved successfully.")
        self.assertContains(page, "crm/alerts.js")
        self.assertContains(page, '<div class="notification-stack">')
        self.assertContains(page, '<div class="alert" role="alert">Saved successfully.</div>')
        self.assertLess(page.content.index(b'class="notification-stack"'), page.content.index(b'class="app-shell"'))
        self.client.post(f"/records/contacts/{contact.pk}/note/", {"body": "Spoke today"})
        self.assertContains(self.client.get(response.url), "Spoke today")

    def test_new_contact_form_defaults_temperature_to_cold(self):
        response = self.client.get("/records/contacts/new/")
        self.assertContains(response, '<option value="cold" selected>❄️ Cold</option>', html=True)

        response = self.client.post("/records/contacts/new/", {
            "first_name": "", "temperature": Contact.Temperature.HOT,
        })
        self.assertEqual(response.context["form"]["temperature"].value(), Contact.Temperature.HOT)

        Contact.objects.filter(pk=self.contact.pk).update(status=Contact.Status.WORKING, temperature="")
        response = self.client.get(f"/records/contacts/{self.contact.pk}/edit/")
        self.assertEqual(response.context["form"]["temperature"].value(), "")

        self.client.post("/records/contacts/new/", {
            "first_name": "Cold contact", "temperature": Contact.Temperature.COLD,
        })
        self.assertEqual(Contact.objects.get(first_name="Cold contact").temperature, Contact.Temperature.COLD)

    def test_company_label_and_new_contact_company_country_and_followup(self):
        self.assertContains(self.client.get("/records/companies/new/"), "New company")
        before = timezone.now()
        response = self.client.post("/records/contacts/new/", {
            "first_name": "Ari", "company": "__new__", "new_company": "New Company",
            "email": "ari@example.co.uk",
        })
        self.assertEqual(response.status_code, 302)
        contact = Contact.objects.get(first_name="Ari")
        self.assertEqual(contact.company.name, "New Company")
        self.assertEqual(contact.location.code, "GB")
        task = Task.objects.get(contact=contact)
        self.assertEqual(task.owner, self.user)
        self.assertEqual(task.title, "Contact Ari")
        self.assertLess(abs(task.due_at - (before + timedelta(days=1))), timedelta(seconds=5))
        self.assertContains(self.client.get("/records/contacts/"), "flags/gb.gif")
        self.assertContains(self.client.get(response.url), "United Kingdom")
        edit = self.client.post(f"/records/contacts/{contact.pk}/edit/", {
            "first_name": "Ari", "company": contact.company.pk,
            "email": "ari@example.co.uk", "location": "ID",
        })
        self.assertEqual(edit.status_code, 302)
        contact.refresh_from_db()
        self.assertEqual(contact.location.code, "ID")
        self.assertEqual(Task.objects.filter(contact=contact).count(), 1)

    def test_contact_country_guess_is_optional_and_overridable(self):
        cases = [
            ("Indonesia", "person@example.id", "", "", "ID"),
            ("Global", "person@example.com", "", "", ""),
            ("Override", "person@example.co.uk", "ID", "", "ID"),
            ("Cleared", "person@example.co.uk", "", "1", ""),
        ]
        for name, email, location, manual, expected in cases:
            response = self.client.post("/records/contacts/new/", {
                "first_name": name, "email": email, "location": location, "location_manual": manual,
            })
            self.assertEqual(response.status_code, 302)
            self.assertEqual(Contact.objects.get(first_name=name).location.code, expected)

    def test_existing_contact_country_migration_preserves_manual_location(self):
        unknown = Contact.objects.create(first_name="Unknown", email="a@example.id")
        known = Contact.objects.create(first_name="Known", email="b@example.id", location="GB")
        migration = import_module("crm.migrations.0006_guess_existing_contact_locations")
        migration.guess_locations(apps, SimpleNamespace(connection=connection))
        unknown.refresh_from_db()
        known.refresh_from_db()
        self.assertEqual(unknown.location.code, "ID")
        self.assertEqual(known.location.code, "GB")

    def test_new_company_requires_permission_and_valid_contact(self):
        editor = get_user_model().objects.create_user("editor", password="strong-password")
        editor.user_permissions.add(Permission.objects.get(codename="add_contact"))
        self.client.force_login(editor)
        response = self.client.post("/records/contacts/new/", {
            "first_name": "Test", "company": "__new__", "new_company": "Unauthorized",
        })
        self.assertContains(response, "permission to add a company")
        self.assertFalse(Company.objects.filter(name="Unauthorized").exists())
        self.assertFalse(Contact.objects.filter(first_name="Test").exists())
        editor.user_permissions.add(Permission.objects.get(codename="add_company"))
        self.client.force_login(get_user_model().objects.get(pk=editor.pk))
        self.client.post("/records/contacts/new/", {"company": "__new__", "new_company": "Invalid Contact"})
        self.assertFalse(Company.objects.filter(name="Invalid Contact").exists())

    def test_contact_shortcuts_create_related_task_file_and_document(self):
        detail = self.client.get(f"/records/contacts/{self.contact.pk}/")
        for label in ["+ Add task", "+ Document", "+ File", "+ Add deal"]:
            self.assertContains(detail, label)
        query = f"?contact={self.contact.pk}"
        task_form = self.client.get("/records/tasks/new/" + query)
        self.assertEqual(task_form.context["form"].initial["contact"], self.contact)
        self.assertEqual(task_form.context["form"]["company"].value(), self.company.pk)
        response = self.client.post("/records/tasks/new/" + query, {
            "title": "Call back", "owner": self.user.pk, "contact": self.contact.pk,
            "company": self.company.pk, "priority": "normal",
        })
        self.assertRedirects(response, f"/records/contacts/{self.contact.pk}/")
        self.assertTrue(Task.objects.filter(contact=self.contact, company=self.company, title="Call back").exists())
        file_form = self.client.get("/attachments/new/" + query)
        self.assertEqual(file_form.context["form"].initial["contact"], self.contact)
        response = self.client.post("/attachments/new/" + query, {
            "title": "Contact file", "file": SimpleUploadedFile("file.txt", b"test"), "contact": self.contact.pk,
        })
        self.assertRedirects(response, f"/records/contacts/{self.contact.pk}/")
        attachment = Attachment.objects.get(title="Contact file")
        self.addCleanup(attachment.file.delete, False)
        self.assertEqual(attachment.contact, self.contact)
        document_form = self.client.get("/documents/new/" + query)
        self.assertEqual(document_form.context["form"].initial["contact"], self.contact)
        deal_form = self.client.get("/records/deals/new/" + query)
        self.assertEqual(deal_form.context["form"].initial["contact"], self.contact)
        response = self.client.post("/records/deals/new/" + query, {
            "name": "Contact deal", "owner": self.user.pk, "contact": self.contact.pk,
            "stage": Stage.objects.get(name="New").pk, "value": "150", "currency": "EUR",
            "expected_expiration": "",
        })
        self.assertRedirects(response, f"/records/contacts/{self.contact.pk}/")
        self.assertTrue(Deal.objects.filter(contact=self.contact, name="Contact deal").exists())
        self.assertContains(self.client.get(response.url), "Contact deal")
        other = Contact.objects.create(first_name="Other")
        Deal.objects.create(name="Other contact deal", owner=self.user, contact=other,
                            stage=Stage.objects.get(name="New"), value="50", currency="EUR")
        self.assertNotContains(self.client.get(response.url), "Other contact deal")

    def test_contact_task_company_is_optional_and_overridable(self):
        contact = Contact.objects.create(first_name="No company")
        response = self.client.get(f"/records/tasks/new/?contact={contact.pk}")
        self.assertIsNone(response.context["form"]["company"].value())

        query = f"?contact={self.contact.pk}"
        other_company = Company.objects.create(name="Other company")
        for company in (other_company.pk, ""):
            with self.subTest(company=company):
                title = f"Custom company {company or 'cleared'}"
                response = self.client.post("/records/tasks/new/" + query, {
                    "title": title, "owner": self.user.pk,
                    "contact": self.contact.pk, "company": company, "priority": "normal",
                })
                self.assertRedirects(response, f"/records/contacts/{self.contact.pk}/")
                task = Task.objects.get(title=title)
                self.assertEqual(task.company_id, company or None)

    def test_deal_amount_currency_and_converted_pipeline_total(self):
        stage = Stage.objects.get(name="New")
        ExchangeRate.objects.create(currency="USD", eur_per_unit=Decimal("0.9"))
        ExchangeRate.objects.create(currency="GBP", eur_per_unit=Decimal("1.2"))
        data = {"name": "Large deal", "stage": stage.pk, "owner": self.user.pk,
                "value": "300,000.25", "currency": "USD",
                "expected_expiration": (timezone.localdate() + timedelta(days=30)).isoformat()}
        response = self.client.post("/records/deals/new/", data)
        self.assertEqual(response.status_code, 302)
        deal = Deal.objects.get(name="Large deal")
        self.assertEqual(deal.value, Decimal("300000.25"))
        self.assertEqual(deal.currency, "USD")
        self.assertContains(self.client.get(response.url), "USD 300,000.25")
        Deal.objects.create(name="Sterling", stage=stage, owner=self.user, value="50", currency="GBP")
        dashboard = self.client.get("/")
        self.assertContains(dashboard, "USD 300,000")
        self.assertContains(dashboard, "GBP 50")
        self.assertContains(dashboard, "EUR 270,060")
        data["value"] = "30,00"
        self.assertContains(self.client.post("/records/deals/new/", data), "valid amount")
        data["value"] = "100"
        data["currency"] = ""
        self.assertContains(self.client.post("/records/deals/new/", data), "This field is required")

    def test_pipeline_rounds_total_after_conversion(self):
        stage = Stage.objects.get(name="New")
        ExchangeRate.objects.create(currency="USD", eur_per_unit=Decimal("0.8"))
        Deal.objects.create(name="One", stage=stage, owner=self.user, value="0.49", currency="EUR")
        Deal.objects.create(name="Two", stage=stage, owner=self.user, value="0.49", currency="EUR")
        Deal.objects.create(name="Three", stage=stage, owner=self.user, value="10.65", currency="USD")
        response = self.client.get("/")
        self.assertEqual(response.context["pipeline_total"], Decimal("10"))
        self.assertContains(response, "EUR 10")
        self.assertContains(response, "USD 11")

    @override_settings(CRM_REPORTING_CURRENCY="GBP")
    def test_pipeline_supports_non_euro_reporting_currency(self):
        stage = Stage.objects.get(name="New")
        ExchangeRate.objects.create(currency="USD", eur_per_unit=Decimal("0.9"))
        ExchangeRate.objects.create(currency="GBP", eur_per_unit=Decimal("1.2"))
        Deal.objects.create(name="Dollar", stage=stage, owner=self.user, value="100", currency="USD")
        Deal.objects.create(name="Euro", stage=stage, owner=self.user, value="30", currency="EUR")
        Deal.objects.create(name="Pound", stage=stage, owner=self.user, value="5", currency="GBP")
        response = self.client.get("/")
        self.assertEqual(response.context["pipeline_total"], Decimal("105"))
        self.assertContains(response, "GBP 105")

    @override_settings(CRM_REPORTING_CURRENCY="GBP")
    def test_pipeline_flags_missing_rates_and_unspecified_currency(self):
        stage = Stage.objects.get(name="New")
        Deal.objects.create(name="Unknown", stage=stage, owner=self.user, value="100", currency="")
        Deal.objects.create(name="Dollar", stage=stage, owner=self.user, value="50", currency="USD")
        response = self.client.get("/")
        self.assertIsNone(response.context["pipeline_total"])
        self.assertEqual(response.context["missing_currencies"], ["", "GBP", "USD"])
        self.assertContains(response, "Unavailable")
        self.assertContains(response, "unspecified")
        self.assertContains(response, "GBP")
        self.assertContains(response, "USD")

    @override_settings(CRM_REPORTING_CURRENCY="GBP")
    def test_pipeline_does_not_require_rate_for_same_currency(self):
        stage = Stage.objects.get(name="New")
        Deal.objects.create(name="Pound", stage=stage, owner=self.user, value="2.50", currency="GBP")
        response = self.client.get("/")
        self.assertEqual(response.context["pipeline_total"], Decimal("3"))
        self.assertContains(response, "GBP 3")

    def test_manual_exchange_rate_admin_validation(self):
        response = self.client.post("/admin/crm/exchangerate/add/", {
            "currency": "USD", "eur_per_unit": "0",
        })
        self.assertEqual(response.status_code, 200)
        self.assertFalse(ExchangeRate.objects.filter(currency="USD").exists())
        response = self.client.post("/admin/crm/exchangerate/add/", {
            "currency": "USD", "eur_per_unit": "0.91",
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(ExchangeRate.objects.get(currency="USD").eur_per_unit, Decimal("0.91"))

    @override_settings(CRM_REPORTING_CURRENCY="USD")
    def test_expired_deals_excluded_after_expiration_date(self):
        today = timezone.localdate()
        stage = Stage.objects.get(name="New")
        closed_stage = Stage.objects.get(name="Won")
        def make_deal(name, value, expiration, stage=stage):
            return Deal.objects.create(name=name, stage=stage, owner=self.user, value=value,
                                       currency="USD", expected_expiration=expiration)

        expired = make_deal("Expired deal", 1000, today - timedelta(days=1))
        due_today = make_deal("Due today", 100, today)
        future = make_deal("Future deal", 10, today + timedelta(days=1))
        legacy = make_deal("Legacy deal", 1, None)
        closed = make_deal("Won deal", 5000, today - timedelta(days=1), stage=closed_stage)
        self.assertEqual(expired.status, "Expired")
        self.assertEqual(due_today.status, "Active")
        self.assertEqual(future.status, "Active")
        self.assertEqual(legacy.status, "No expiry date")
        self.assertEqual(closed.status, "Closed")

        dashboard = self.client.get("/")
        self.assertEqual(dashboard.context["deal_count"], 3)
        self.assertEqual(dashboard.context["pipeline_total"], Decimal("111"))
        self.assertNotContains(dashboard, "Expired deal")
        self.assertNotContains(dashboard, "Won deal")
        self.assertContains(dashboard, "Due today")
        self.assertContains(self.client.get(f"/records/deals/{expired.pk}/"), "Expired")
        self.assertContains(self.client.get("/records/deals/"), "No expiry date")

        with patch("django.utils.timezone.localdate", return_value=today + timedelta(days=1)):
            self.assertEqual(due_today.status, "Expired")
            self.assertEqual(self.client.get("/").context["deal_count"], 2)

        response = self.client.post(f"/records/deals/{expired.pk}/edit/", {
            "name": expired.name, "stage": stage.pk, "owner": self.user.pk,
            "value": "1000", "currency": "USD",
            "expected_expiration": (today + timedelta(days=30)).isoformat(),
        })
        self.assertEqual(response.status_code, 302)
        self.assertContains(self.client.get(response.url), "Active")
        self.assertEqual(self.client.get("/").context["deal_count"], 4)

    def test_new_deal_expiration_defaults_to_one_calendar_month(self):
        cases = [
            (date(2024, 1, 31), date(2024, 2, 29)),
            (date(2025, 1, 31), date(2025, 2, 28)),
            (date(2026, 12, 31), date(2027, 1, 31)),
        ]
        for today, expected in cases:
            with self.subTest(today=today), patch("crm.models.timezone.localdate", return_value=today):
                self.assertEqual(Deal().expected_expiration, expected)
                response = self.client.get("/records/deals/new/")
                self.assertEqual(response.context["form"]["expected_expiration"].value(), expected)
                admin_form = self.client.get("/admin/crm/deal/add/").context["adminform"].form
                self.assertEqual(admin_form["expected_expiration"].value(), expected)

    def test_deal_expiration_can_be_cleared(self):
        stage = Stage.objects.get(name="New")
        response = self.client.post("/records/deals/new/", {
            "name": "No expiry", "stage": stage.pk, "owner": self.user.pk,
            "value": "100", "currency": "USD", "expected_expiration": "",
        })
        self.assertEqual(response.status_code, 302)
        deal = Deal.objects.get(name="No expiry")
        self.assertIsNone(deal.expected_expiration)
        self.assertEqual(deal.status, "No expiry date")
        edit_form = self.client.get(f"/records/deals/{deal.pk}/edit/").context["form"]
        self.assertIsNone(edit_form["expected_expiration"].value())
        self.assertFalse(edit_form.fields["expected_expiration"].required)
        admin_form = self.client.get("/admin/crm/deal/add/").context["adminform"].form
        self.assertFalse(admin_form.fields["expected_expiration"].required)

    def test_deal_shortcuts_create_related_task_file_and_document(self):
        deal = Deal.objects.create(name="Project", stage=Stage.objects.get(name="New"),
                                   owner=self.user, expected_expiration=timezone.localdate())
        detail = self.client.get(f"/records/deals/{deal.pk}/")
        for label in ["+ Add task", "+ Document", "+ File"]:
            self.assertContains(detail, label)
        query = f"?deal={deal.pk}"
        task_form = self.client.get("/records/tasks/new/" + query)
        self.assertEqual(task_form.context["form"].initial["deal"], deal)
        response = self.client.post("/records/tasks/new/" + query, {
            "title": "Call supplier", "owner": self.user.pk, "deal": deal.pk, "priority": "normal",
        })
        self.assertRedirects(response, f"/records/deals/{deal.pk}/")
        self.assertTrue(Task.objects.filter(deal=deal, title="Call supplier").exists())
        file_form = self.client.get("/attachments/new/" + query)
        self.assertEqual(file_form.context["form"].initial["deal"], deal)
        response = self.client.post("/attachments/new/" + query, {
            "title": "Deal file", "file": SimpleUploadedFile("file.txt", b"test"), "deal": deal.pk,
        })
        self.assertRedirects(response, f"/records/deals/{deal.pk}/")
        attachment = Attachment.objects.get(title="Deal file")
        self.addCleanup(attachment.file.delete, False)
        self.assertEqual(attachment.deal, deal)
        document_form = self.client.get("/documents/new/" + query)
        self.assertEqual(document_form.context["form"].initial["deal"], deal)
        response = self.client.post("/documents/new/" + query, {
            "kind": "quote", "number": "Q-deal", "status": "draft", "issue_date": "2026-01-01",
            "tax_rate": "0", "deal": deal.pk,
            "items-TOTAL_FORMS": "1", "items-INITIAL_FORMS": "0",
            "items-MIN_NUM_FORMS": "1", "items-MAX_NUM_FORMS": "1000",
            "items-0-description": "Service", "items-0-quantity": "1", "items-0-unit_price": "10",
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(SalesDocument.objects.get(number="Q-deal").deal, deal)
        self.assertContains(self.client.get(f"/records/deals/{deal.pk}/"), "Q-deal")

    def test_quote_number_suggestion_skips_existing_and_is_editable(self):
        SalesDocument.objects.create(kind="quote", number="Q-000002")
        SalesDocument.objects.create(kind="invoice", number="Q-000005")
        response = self.client.get("/documents/new/")
        self.assertEqual(response.context["quote_suggestion"], "Q-000006")
        self.assertContains(response, 'data-quote-suggestion="Q-000006"')

    def test_task_reminder_reset_when_time_changes(self):
        task = Task.objects.create(title="Call", owner=self.user, remind_at=timezone.now(), reminded_at=timezone.now())
        response = self.client.post(f"/records/tasks/{task.pk}/edit/", {
            "title": "Call", "owner": self.user.pk, "priority": "normal",
            "remind_at": "2027-01-01T10:00",
        })
        self.assertEqual(response.status_code, 302)
        task.refresh_from_db()
        self.assertIsNone(task.reminded_at)

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_reminders_sent_once_and_completed_tasks_skipped(self):
        past = timezone.now() - timedelta(minutes=5)
        task = Task.objects.create(title="Call Sam", owner=self.user, remind_at=past)
        Task.objects.create(title="Done", owner=self.user, remind_at=past, completed=True)
        Task.objects.create(title="Archived", owner=self.user, remind_at=past, archived=True)
        call_command("send_reminders", stdout=StringIO())
        call_command("send_reminders", stdout=StringIO())
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["alex@example.com"])
        task.refresh_from_db()
        self.assertIsNotNone(task.reminded_at)

    def test_documents_validate_calculate_and_download(self):
        response = self.client.post("/documents/new/", {
            "kind": "quote", "number": "Q-1", "status": "draft", "issue_date": "2026-01-01",
            "tax_rate": "10", "company": self.company.pk,
            "items-TOTAL_FORMS": "1", "items-INITIAL_FORMS": "0",
            "items-MIN_NUM_FORMS": "1", "items-MAX_NUM_FORMS": "1000",
            "items-0-description": "Service", "items-0-quantity": "2", "items-0-unit_price": "19.99",
        })
        self.assertEqual(response.status_code, 302, response.context and response.context["form"].errors)
        document = SalesDocument.objects.get(number="Q-1")
        self.assertEqual(document.total, Decimal("43.98"))
        self.assertContains(self.client.get(response.url), "43.98")
        pdf = self.client.get(reverse("document_pdf", args=[document.pk]))
        self.assertEqual(pdf["Content-Type"], "application/pdf")
        self.assertTrue(pdf.content.startswith(b"%PDF"))

    def test_attachment_validation_and_private_download(self):
        file = SimpleUploadedFile("notes.txt", b"private text", content_type="text/plain")
        response = self.client.post("/attachments/new/", {"title": "Notes", "file": file, "contact": self.contact.pk})
        self.assertEqual(response.status_code, 302)
        from .models import Attachment
        attachment = Attachment.objects.get(title="Notes")
        self.addCleanup(attachment.file.delete, False)
        response = self.client.get(reverse("attachment_download", args=[attachment.pk]))
        self.assertEqual(b"".join(response.streaming_content), b"private text")
        self.client.logout()
        self.assertEqual(self.client.get(reverse("attachment_download", args=[attachment.pk])).status_code, 302)
        self.client.force_login(self.user)
        response = self.client.post("/attachments/new/", {"title": "Bad", "file": SimpleUploadedFile("bad.exe", b"x")})
        self.assertContains(response, "File extension")

    @patch("crm.views.mailbox.send")
    def test_email_template_and_send_activity(self, send):
        template = EmailTemplate.objects.create(name="Hello", subject="Hi {first_name}", body="Hello {company}")
        response = self.client.get("/outlook/compose/", {"contact": self.contact.pk, "template": template.pk})
        self.assertContains(response, "Hi Sam")
        self.assertContains(response, "Hello Acorn")
        response = self.client.post("/outlook/compose/", {
            "contact": self.contact.pk, "recipient": self.contact.email, "subject": "Hi Sam", "body": "Hello Acorn",
        })
        self.assertEqual(response.status_code, 302)
        send.assert_called_once_with(self.user, self.contact.email, "Hi Sam", "Hello Acorn")
        self.assertTrue(EmailActivity.objects.filter(contact=self.contact, subject="Hi Sam", body="Hello Acorn").exists())
        self.assertContains(self.client.get(reverse("resource_detail", args=["contacts", self.contact.pk])), "Hello Acorn")

    @patch("crm.views.mailbox.send", side_effect=mailbox.MailError("Unable to send"))
    def test_email_failure_keeps_draft_and_creates_no_activity(self, send):
        response = self.client.post("/outlook/compose/", {
            "contact": self.contact.pk, "recipient": self.contact.email, "subject": "Hello", "body": "A message",
        })
        self.assertContains(response, "Unable to send")
        self.assertContains(response, "A message")
        self.assertFalse(EmailActivity.objects.exists())

    @patch("crm.views.mailbox.send")
    def test_multiple_email_personalizes_and_records_each_contact(self, send):
        other = Contact.objects.create(first_name="Taylor", last_name="Kim", email="taylor@example.com")
        template = EmailTemplate.objects.create(name="Personal", subject="Hi {first_name}", body="Hello {company} {last_name}")
        url = reverse("email_compose_multiple")
        page = self.client.get(url, {"template": template.pk, "contact": self.contact.pk})
        self.assertContains(page, "Hi {first_name}")
        self.assertContains(page, "Hello {company} {last_name}")
        self.assertContains(page, 'name="contacts"')
        self.assertContains(page, "Sam Lee — sam@example.com — Acorn — No tags — ❄️ Cold")
        self.assertContains(page, "Taylor Kim — taylor@example.com — No company — No tags — ❄️ Cold")
        self.assertContains(self.client.get(reverse("email_compose")), url)
        response = self.client.post(url, {
            "contacts": [self.contact.pk, other.pk],
            "subject": "Hi {first_name}", "body": "Hello {company} {last_name}",
        })
        self.assertRedirects(response, f"{url}?result=1")
        self.assertEqual(send.call_count, 2)
        send.assert_any_call(self.user, self.contact.email, "Hi Sam", "Hello Acorn Lee")
        send.assert_any_call(self.user, other.email, "Hi Taylor", "Hello  Kim")
        self.assertTrue(EmailActivity.objects.filter(contact=self.contact, subject="Hi Sam", body="Hello Acorn Lee", recipient=self.contact.email).exists())
        self.assertTrue(EmailActivity.objects.filter(contact=other, subject="Hi Taylor", body="Hello  Kim", recipient=other.email).exists())
        self.assertContains(self.client.get(reverse("resource_detail", args=["contacts", other.pk])), "Hello  Kim")
        result = self.client.get(response.url)
        self.assertContains(result, "Submitted to the mail server:")
        self.assertContains(result, "Sam Lee")
        self.assertContains(result, "Taylor Kim")
        self.assertEqual(send.call_count, 2)

    def test_sent_email_activity_expands_safely_and_identifies_missing_body(self):
        EmailActivity.objects.create(
            user=self.user, contact=self.contact, subject="New message", recipient=self.contact.email,
            body="Hello <script>alert('x')</script>\nSecond line",
        )
        EmailActivity.objects.create(
            user=self.user, contact=self.contact, subject="Old message", recipient=self.contact.email,
        )
        EmailActivity.objects.create(
            user=self.user, contact=self.contact, subject="Received message", recipient=self.contact.email,
            direction=EmailActivity.Direction.RECEIVED,
        )
        viewer = get_user_model().objects.create_user("email_history_viewer")
        self.client.force_login(viewer)
        response = self.client.get(reverse("resource_detail", args=["contacts", self.contact.pk]))
        self.assertContains(response, "<summary><strong>Sent: New message</strong>")
        self.assertContains(response, "<summary><strong>Sent: Old message</strong>")
        self.assertContains(response, "Hello &lt;script&gt;alert(&#x27;x&#x27;)&lt;/script&gt;\nSecond line")
        self.assertNotContains(response, "<script>alert('x')</script>")
        self.assertContains(response, "Message body was not saved for this email.", count=1)
        self.assertContains(response, "Received: Received message")
        self.assertNotContains(response, "<summary><strong>Received:")
        self.client.logout()
        self.assertEqual(self.client.get(reverse("resource_detail", args=["contacts", self.contact.pk])).status_code, 302)

    def test_multiple_email_contact_labels_show_tags_and_effective_temperature(self):
        Contact.objects.filter(pk=self.contact.pk).update(
            tags="partner, aviation", created_at=timezone.now() - timedelta(days=31),
        )
        Contact.objects.create(first_name="No temperature", status=Contact.Status.WORKING)
        page = self.client.get(reverse("email_compose_multiple"))
        self.assertContains(page, "Sam Lee — sam@example.com — Acorn — partner, aviation — 🧊🧊 Frozen")
        self.assertContains(page, "No temperature — No email address — No company — No tags — No temperature")

    @patch("crm.views.mailbox.send")
    def test_multiple_email_retries_only_confirmed_failures(self, send):
        failed = Contact.objects.create(first_name="Failed", email="failed@example.com")
        uncertain = Contact.objects.create(first_name="Uncertain", email="uncertain@example.com")
        confirmed_error = mailbox.MailError("Recipient refused")
        confirmed_error.__cause__ = smtplib.SMTPRecipientsRefused({})
        def send_result(user, recipient, subject, body):
            if recipient == failed.email:
                raise confirmed_error
            if recipient == uncertain.email:
                raise mailbox.MailError("Connection lost")

        send.side_effect = send_result
        url = reverse("email_compose_multiple")
        response = self.client.post(url, {
            "contacts": [self.contact.pk, failed.pk, uncertain.pk], "subject": "Hello", "body": "Message",
        })
        result = self.client.get(response.url)
        self.assertContains(result, "Not sent; selected below for retry:")
        self.assertContains(result, "Delivery could not be confirmed")
        self.assertEqual(list(result.context["form"]["contacts"].value()), [failed.pk])
        self.assertEqual(EmailActivity.objects.filter(subject="Hello").count(), 1)
        self.assertTrue(EmailActivity.objects.filter(contact=self.contact).exists())
        send.reset_mock()
        send.side_effect = None
        retry = self.client.post(url, {"contacts": [failed.pk], "subject": "Hello", "body": "Message"})
        self.assertEqual(retry.status_code, 302)
        send.assert_called_once_with(self.user, failed.email, "Hello", "Message")
        self.assertEqual(EmailActivity.objects.filter(subject="Hello").count(), 2)

    def test_multiple_email_unconfigured_mailbox_is_confirmed_not_sent(self):
        response = self.client.post(reverse("email_compose_multiple"), {
            "contacts": [self.contact.pk], "subject": "Hello", "body": "Message",
        })
        result = self.client.get(response.url)
        self.assertContains(result, "Connect your mailbox first.")
        self.assertContains(result, "Not sent; selected below for retry:")
        self.assertEqual(list(result.context["form"]["contacts"].value()), [self.contact.pk])
        self.assertFalse(EmailActivity.objects.exists())

    @patch("crm.views.mailbox.send")
    def test_multiple_email_rejects_bad_selection_before_sending(self, send):
        url = reverse("email_compose_multiple")
        missing = Contact.objects.create(first_name="Missing")
        duplicate = Contact.objects.create(first_name="Duplicate", email=self.contact.email.upper())
        archived = Contact.objects.create(first_name="Archived", email="archived@example.com", archived=True)
        for selected, error in (
            ([], "This field is required."),
            ([self.contact.pk, missing.pk], "does not have a valid email address"),
            ([self.contact.pk, duplicate.pk], "Multiple selected contacts use"),
            ([archived.pk], "Select a valid choice"),
        ):
            with self.subTest(selected=selected):
                response = self.client.post(url, {"contacts": selected, "subject": "Hello", "body": "Message"})
                self.assertContains(response, error)
        self.assertEqual(send.call_count, 0)
        self.assertFalse(EmailActivity.objects.exists())

    @patch("crm.views.mailbox.send")
    def test_multiple_email_rejects_invalid_personalized_subject_before_sending(self, send):
        Contact.objects.filter(pk=self.contact.pk).update(first_name="X" * 100)
        response = self.client.post(reverse("email_compose_multiple"), {
            "contacts": [self.contact.pk], "subject": "{first_name}" * 3, "body": "Message",
        })
        self.assertContains(response, "personalized subject")
        without_company = Contact.objects.create(first_name="No company", email="no-company@example.com")
        response = self.client.post(reverse("email_compose_multiple"), {
            "contacts": [without_company.pk], "subject": "Hello", "body": "{company}",
        })
        self.assertContains(response, "personalized message")
        send.assert_not_called()

    def test_multiple_email_requires_permission(self):
        viewer = get_user_model().objects.create_user("multi_email_viewer")
        self.client.force_login(viewer)
        url = reverse("email_compose_multiple")
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.post(url, {}).status_code, 403)

    @patch("crm.views.mailbox.get_message")
    def test_received_message_can_be_linked_and_relinked(self, get_message):
        get_message.return_value = {"subject": "Hello", "sender_address": "sam@example.com",
                                    "received_at": datetime(2026, 1, 1, 10, tzinfo=datetime_timezone.utc)}
        response = self.client.post("/outlook/message/link/", {"message_id": "mail/id", "contact": self.contact.pk})
        self.assertEqual(response.status_code, 302)
        self.assertContains(self.client.get(response.url), "Received: Hello")
        self.client.post("/outlook/message/link/", {"message_id": "mail/id", "contact": self.contact.pk})
        self.assertEqual(EmailActivity.objects.filter(remote_id="mail/id").count(), 1)

    @patch("crm.views.mailbox.inbox")
    def test_connected_mailbox_shows_inbox(self, inbox):
        MailAccount.objects.create(user=self.user, encrypted_password=b"encrypted", email="alex@example.com")
        inbox.return_value = [{
            "id": "mail/id", "subject": "Inbox message", "sender_address": "sender@example.com",
        }]
        self.assertEqual(reverse("outlook_inbox"), "/email/")
        response = self.client.get(reverse("outlook_inbox"))
        self.assertContains(response, "Connected as alex@example.com")
        self.assertContains(response, 'class="skeleton"', count=24)
        self.assertContains(response, f'hx-get="{reverse("email_inbox_table")}"')
        self.assertContains(response, 'hx-trigger="load"')
        self.assertNotContains(response, "Inbox message")
        self.assertContains(response, "Disconnect mailbox")
        inbox.assert_not_called()
        response = self.client.get(reverse("email_inbox_table"), HTTP_HX_REQUEST="true")
        self.assertContains(response, "Inbox message")
        self.assertContains(response, "?id=mail/id")
        self.assertNotContains(response, "skeleton")
        self.assertNotContains(response, "<html")
        self.assertIn("no-store", response["Cache-Control"])
        inbox.assert_called_once_with(self.user)

    def test_old_inbox_url_redirects_to_email(self):
        response = self.client.get("/outlook/?test=1")
        self.assertRedirects(response, "/email/?test=1", status_code=301)

    @patch("crm.views.mailbox.inbox")
    def test_inbox_without_account_does_not_fetch_mail(self, inbox):
        response = self.client.get(reverse("outlook_inbox"))
        self.assertContains(response, "Connect your mailbox")
        self.assertNotContains(response, 'hx-trigger="load"')
        response = self.client.get(reverse("email_inbox_table"), HTTP_HX_REQUEST="true")
        self.assertContains(response, "Your mailbox is disconnected.")
        inbox.assert_not_called()

    @patch("crm.views.mailbox.inbox")
    def test_inbox_partial_handles_empty_mailbox_and_mail_errors(self, inbox):
        MailAccount.objects.create(user=self.user, encrypted_password=b"encrypted", email="alex@example.com")
        inbox.return_value = []
        response = self.client.get(reverse("email_inbox_table"), HTTP_HX_REQUEST="true")
        self.assertContains(response, "No messages to show.")
        inbox.side_effect = mailbox.MailError("IMAP connection failed.")
        response = self.client.get(reverse("email_inbox_table"), HTTP_HX_REQUEST="true")
        self.assertContains(response, "IMAP connection failed.")
        self.assertContains(response, "Try again")
        self.assertNotContains(response, "No messages to show.")
        self.assertNotContains(response, "<table")

    @patch("crm.views.mailbox.inbox")
    def test_inbox_partial_requires_login(self, inbox):
        self.client.logout()
        response = self.client.get(reverse("email_inbox_table"), HTTP_HX_REQUEST="true")
        self.assertRedirects(response, "/accounts/login/?next=/email/inbox/")
        inbox.assert_not_called()

    def mailbox_form(self, **overrides):
        data = {"email": "alex@example.com", "password": "private-password",
                "imap_host": "mail.livemail.co.uk", "imap_port": "993",
                "smtp_host": "smtp.livemail.co.uk", "smtp_port": "465"}
        data.update(overrides)
        return data

    @override_settings(MAIL_CREDENTIAL_ENCRYPTION_KEY=Fernet.generate_key().decode())
    @patch("crm.mailbox.smtplib.SMTP_SSL")
    @patch("crm.mailbox.imaplib.IMAP4_SSL")
    def test_connect_checks_both_servers_and_encrypts_password(self, imap_class, smtp_class):
        imap = imap_class.return_value.__enter__.return_value
        imap.select.return_value = ("OK", [b"0"])
        imap.response.return_value = ("UIDVALIDITY", [b"123"])
        response = self.client.post(reverse("email_config"), self.mailbox_form(
            imap_host="imap.example.com", imap_port="1993", smtp_host="smtp.example.com", smtp_port="1465",
        ))
        self.assertEqual(response.status_code, 302)
        account = MailAccount.objects.get(user=self.user)
        self.assertNotIn(b"private-password", bytes(account.encrypted_password))
        self.assertEqual(mailbox.credentials(self.user)[1], "private-password")
        imap.login.assert_called_once_with("alex@example.com", "private-password")
        smtp_class.return_value.__enter__.return_value.login.assert_called_once_with("alex@example.com", "private-password")
        self.assertEqual(imap_class.call_args.args, ("imap.example.com", 1993))
        self.assertEqual(smtp_class.call_args.args, ("smtp.example.com", 1465))
        self.assertEqual((account.imap_host, account.imap_port), ("imap.example.com", 1993))
        self.assertEqual((account.smtp_host, account.smtp_port), ("smtp.example.com", 1465))
        self.assertEqual(imap_class.call_args.kwargs["ssl_context"].minimum_version.name, "TLSv1_2")
        self.assertEqual(smtp_class.call_args.kwargs["context"].minimum_version.name, "TLSv1_2")

    @override_settings(MAIL_CREDENTIAL_ENCRYPTION_KEY=Fernet.generate_key().decode())
    @patch("crm.mailbox.smtplib.SMTP_SSL")
    @patch("crm.mailbox.imaplib.IMAP4_SSL")
    def test_failed_smtp_connect_does_not_replace_credentials(self, imap_class, smtp_class):
        import smtplib
        imap = imap_class.return_value.__enter__.return_value
        imap.select.return_value = ("OK", [b"0"])
        imap.response.return_value = ("UIDVALIDITY", [b"123"])
        smtp_class.return_value.__enter__.return_value.login.side_effect = smtplib.SMTPAuthenticationError(535, b"failed")
        account = MailAccount.objects.create(user=self.user, email="old@example.com", encrypted_password=b"old",
                                             imap_host="old.example.com", imap_port=993,
                                             smtp_host="old-smtp.example.com", smtp_port=465)
        response = self.client.post(reverse("outlook_connect"), self.mailbox_form())
        self.assertContains(response, "SMTP connection or sending failed")
        self.assertNotContains(response, "private-password")
        account.refresh_from_db()
        self.assertEqual(account.email, "old@example.com")
        self.assertEqual(bytes(account.encrypted_password), b"old")
        self.assertEqual(account.imap_host, "old.example.com")
        self.assertEqual(account.smtp_host, "old-smtp.example.com")

    @patch("crm.mailbox.smtplib.SMTP_SSL")
    @patch("crm.mailbox.imaplib.IMAP4_SSL")
    def test_connection_dry_run_checks_both_servers_without_saving_or_sending(self, imap_class, smtp_class):
        account = MailAccount.objects.create(user=self.user, email="old@example.com", encrypted_password=b"old",
                                             imap_host="old.example.com", imap_port=993,
                                             smtp_host="old-smtp.example.com", smtp_port=465)
        imap = imap_class.return_value.__enter__.return_value
        imap.select.return_value = ("OK", [b"0"])
        imap.response.return_value = ("UIDVALIDITY", [b"123"])
        response = self.client.post(reverse("email_config"), self.mailbox_form(action="test"))
        self.assertContains(response, "IMAP and SMTP connection test successful")
        self.assertContains(response, "No settings were saved and no email was sent")
        self.assertContains(response, 'class="btn btn-info btn-test-connection"')
        self.assertContains(response, 'class="btn btn-secondary" href="/email/"')
        self.assertNotContains(response, "private-password")
        imap.login.assert_called_once_with("alex@example.com", "private-password")
        smtp = smtp_class.return_value.__enter__.return_value
        smtp.login.assert_called_once_with("alex@example.com", "private-password")
        smtp.send_message.assert_not_called()
        account.refresh_from_db()
        self.assertEqual(account.email, "old@example.com")
        self.assertEqual(account.imap_host, "old.example.com")
        self.assertEqual(account.smtp_host, "old-smtp.example.com")
        self.assertEqual(bytes(account.encrypted_password), b"old")

    @patch("crm.mailbox.smtplib.SMTP_SSL")
    @patch("crm.mailbox.imaplib.IMAP4_SSL")
    def test_connection_dry_run_reports_failure_without_saving(self, imap_class, smtp_class):
        import imaplib
        imap = imap_class.return_value.__enter__.return_value
        imap.login.side_effect = imaplib.IMAP4.error("failed")
        response = self.client.post(reverse("email_config"), self.mailbox_form(action="test"))
        self.assertContains(response, "IMAP connection failed")
        self.assertNotContains(response, "private-password")
        smtp_class.assert_not_called()
        self.assertFalse(MailAccount.objects.exists())

    @patch("crm.mailbox.smtplib.SMTP_SSL")
    @patch("crm.mailbox.imaplib.IMAP4_SSL")
    def test_connection_dry_run_reports_smtp_failure_without_saving(self, imap_class, smtp_class):
        import smtplib
        imap = imap_class.return_value.__enter__.return_value
        imap.select.return_value = ("OK", [b"0"])
        imap.response.return_value = ("UIDVALIDITY", [b"123"])
        smtp_class.return_value.__enter__.return_value.login.side_effect = smtplib.SMTPAuthenticationError(535, b"failed")
        response = self.client.post(reverse("email_config"), self.mailbox_form(action="test"))
        self.assertContains(response, "SMTP connection or sending failed")
        self.assertNotContains(response, "private-password")
        self.assertFalse(MailAccount.objects.exists())

    @patch("crm.views.mailbox.test_connection")
    def test_connection_dry_run_validates_fields_and_action(self, test_connection):
        response = self.client.post(reverse("email_config"), self.mailbox_form(action="test", imap_port="0"))
        self.assertContains(response, "greater than or equal to 1")
        self.assertEqual(self.client.post(reverse("email_config"), self.mailbox_form(action="invalid")).status_code, 400)
        test_connection.assert_not_called()

    @override_settings(MAIL_CREDENTIAL_ENCRYPTION_KEY=Fernet.generate_key().decode())
    @patch("crm.mailbox.imaplib.IMAP4_SSL")
    def test_imap_inbox_and_message_use_stable_uids_and_peek(self, imap_class):
        MailAccount.objects.create(user=self.user, email="alex@example.com",
                                   encrypted_password=mailbox.cipher().encrypt(b"password"))
        imap = imap_class.return_value.__enter__.return_value
        imap.select.return_value = ("OK", [b"1"])
        imap.response.return_value = ("UIDVALIDITY", [b"456"])
        raw = b"From: Sam <sam@example.com>\r\nSubject: Hello\r\nDate: Thu, 01 Jan 2026 10:00:00 +0000\r\n\r\nBody text"
        imap.uid.side_effect = [
            ("OK", [b"12"]), ("OK", [(b"header", raw)]),
            ("OK", [b"1 (RFC822.SIZE 100)"]), ("OK", [(b"body", raw)]),
        ]
        messages = mailbox.inbox(self.user)
        self.assertEqual(messages[0]["id"], "imap:alex@example.com:456:12")
        self.assertEqual(mailbox.get_message(self.user, messages[0]["id"])["body"], "Body text")
        imap.select.assert_called_with("INBOX", readonly=True)
        self.assertIn("BODY.PEEK", imap.uid.call_args.args[2])
        with self.assertRaisesMessage(mailbox.MailError, "inbox has changed"):
            mailbox.get_message(self.user, "imap:alex@example.com:999:12")

    @override_settings(MAIL_CREDENTIAL_ENCRYPTION_KEY="")
    def test_connection_requires_encryption_key(self):
        response = self.client.post(reverse("outlook_connect"), self.mailbox_form())
        self.assertContains(response, "MAIL_CREDENTIAL_ENCRYPTION_KEY")
        self.assertNotContains(response, "private-password")
        self.assertFalse(MailAccount.objects.exists())

    @patch("crm.views.mailbox.connect")
    def test_connection_rejects_line_breaks_in_password(self, connect):
        response = self.client.post(reverse("outlook_connect"), self.mailbox_form(password="bad\r\npassword"))
        self.assertContains(response, "password cannot contain a line break")
        connect.assert_not_called()

    @patch("crm.views.mailbox.connect")
    def test_config_rejects_invalid_servers_and_ports(self, connect):
        empty = self.client.post(reverse("email_config"), {})
        self.assertContains(empty, "This field is required")
        response = self.client.post(reverse("email_config"), self.mailbox_form(
            imap_host="https://mail.example.com", smtp_port="65536",
        ))
        self.assertContains(response, "Enter a valid domain name")
        self.assertContains(response, "less than or equal to 65535")
        connect.assert_not_called()

    def test_email_config_shows_only_current_users_settings(self):
        MailAccount.objects.create(user=self.user, email="alex@example.com", encrypted_password=b"secret",
                                   imap_host="imap.example.com", imap_port=1993,
                                   smtp_host="smtp.example.com", smtp_port=1465)
        viewer = get_user_model().objects.create_user("mail_viewer")
        MailAccount.objects.create(user=viewer, email="viewer@example.com", encrypted_password=b"other-secret",
                                   imap_host="other.example.com", imap_port=993,
                                   smtp_host="other-smtp.example.com", smtp_port=465)
        response = self.client.get(reverse("email_config"))
        self.assertContains(response, "alex@example.com")
        self.assertContains(response, "imap.example.com")
        self.assertNotContains(response, "other.example.com")
        self.assertNotContains(response, "secret")
        self.assertIn("no-store", response["Cache-Control"])
        self.client.force_login(viewer)
        response = self.client.get(reverse("email_config"))
        self.assertContains(response, "other.example.com")
        self.assertNotContains(response, "imap.example.com")

    @override_settings(MAIL_CREDENTIAL_ENCRYPTION_KEY=Fernet.generate_key().decode())
    @patch("crm.mailbox.smtplib.SMTP_SSL")
    @patch("crm.mailbox.imaplib.IMAP4_SSL")
    def test_legacy_message_ids_survive_configuration_and_change_with_server(self, imap_class, smtp_class):
        imap = imap_class.return_value.__enter__.return_value
        imap.select.return_value = ("OK", [b"0"])
        imap.response.return_value = ("UIDVALIDITY", [b"123"])
        account = MailAccount.objects.create(user=self.user, email="alex@example.com",
                                              encrypted_password=mailbox.cipher().encrypt(b"password"))
        old_prefix = mailbox.message_prefix(account, mailbox.server_settings(account))
        self.client.post(reverse("email_config"), self.mailbox_form())
        account.refresh_from_db()
        self.assertEqual(mailbox.message_prefix(account, mailbox.server_settings(account)), old_prefix)
        self.client.post(reverse("email_config"), self.mailbox_form(imap_host="new.example.com"))
        account.refresh_from_db()
        self.assertNotEqual(mailbox.message_prefix(account, mailbox.server_settings(account)), old_prefix)
        self.assertTrue(mailbox.message_prefix(account, mailbox.server_settings(account)).startswith("imap2:new.example.com:"))

    @override_settings(MAIL_CREDENTIAL_ENCRYPTION_KEY=Fernet.generate_key().decode())
    @patch("crm.mailbox.smtplib.SMTP_SSL")
    @patch("crm.mailbox.imaplib.IMAP4_SSL")
    def test_saved_personal_servers_are_used_for_inbox_and_sending(self, imap_class, smtp_class):
        MailAccount.objects.create(user=self.user, email="alex@example.com",
                                   encrypted_password=mailbox.cipher().encrypt(b"password"),
                                   imap_host="imap.example.com", imap_port=1993,
                                   smtp_host="smtp.example.com", smtp_port=1465)
        imap = imap_class.return_value.__enter__.return_value
        imap.select.return_value = ("OK", [b"0"])
        imap.response.return_value = ("UIDVALIDITY", [b"123"])
        imap.uid.return_value = ("OK", [b""])
        self.assertEqual(mailbox.inbox(self.user), [])
        mailbox.send(self.user, "sam@example.com", "Hello", "Message")
        self.assertEqual(imap_class.call_args.args, ("imap.example.com", 1993))
        self.assertEqual(smtp_class.call_args.args, ("smtp.example.com", 1465))

    @override_settings(MAIL_CREDENTIAL_ENCRYPTION_KEY=Fernet.generate_key().decode())
    @patch("crm.mailbox.smtplib.SMTP_SSL")
    def test_smtp_send_uses_connected_mailbox_and_disconnect_removes_password(self, smtp_class):
        MailAccount.objects.create(user=self.user, email="alex@example.com",
                                   encrypted_password=mailbox.cipher().encrypt(b"password"))
        mailbox.send(self.user, "sam@example.com", "Hello", "Message text")
        smtp = smtp_class.return_value.__enter__.return_value
        smtp.login.assert_called_once_with("alex@example.com", "password")
        sent = smtp.send_message.call_args.args[0]
        self.assertEqual(sent["From"], "alex@example.com")
        self.assertEqual(sent["To"], "sam@example.com")
        self.assertEqual(sent.get_content().strip(), "Message text")
        self.client.post(reverse("outlook_disconnect"))
        self.assertFalse(MailAccount.objects.filter(user=self.user).exists())

    @override_settings(MAIL_CREDENTIAL_ENCRYPTION_KEY=Fernet.generate_key().decode())
    @patch("crm.mailbox.imaplib.IMAP4_SSL")
    def test_oversized_message_is_rejected_without_fetching_body(self, imap_class):
        MailAccount.objects.create(user=self.user, email="alex@example.com",
                                   encrypted_password=mailbox.cipher().encrypt(b"password"))
        imap = imap_class.return_value.__enter__.return_value
        imap.select.return_value = ("OK", [b"1"])
        imap.response.return_value = ("UIDVALIDITY", [b"456"])
        imap.uid.return_value = ("OK", [b"1 (RFC822.SIZE 10485761)"])
        with self.assertRaisesMessage(mailbox.MailError, "10 MB"):
            mailbox.get_message(self.user, "imap:alex@example.com:456:12")
        imap.uid.assert_called_once_with("fetch", "12", "(RFC822.SIZE)")


class ApiTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser("alex", password="strong-password", email="alex@example.com")
        self.viewer = get_user_model().objects.create_user("viewer", password="strong-password")
        self.stage = Stage.objects.get(name="New")
        self.company = Company.objects.create(name="Acorn")

    def headers(self, user):
        from .models import ApiToken
        return {"HTTP_AUTHORIZATION": f"Bearer {ApiToken.issue(user, 'test')[1]}"}

    def call(self, method, path, user=None, data=None):
        kwargs = self.headers(user or self.admin)
        if data is not None:
            kwargs.update(data=data, content_type="application/json")
        return getattr(self.client, method)(f"/api{path}", **kwargs)

    def test_requires_valid_token_from_active_user(self):
        self.assertEqual(self.client.get("/api/contacts").status_code, 401)
        self.assertEqual(self.client.get("/api/contacts", HTTP_AUTHORIZATION="Bearer crm_wrong").status_code, 401)
        headers = self.headers(self.viewer)
        self.viewer.is_active = False
        self.viewer.save()
        self.assertEqual(self.client.get("/api/contacts", **headers).status_code, 401)

    def test_create_token_command_stores_only_hash(self):
        from .models import ApiToken
        out = StringIO()
        call_command("create_api_token", "viewer", "--name", "Zapier", stdout=out)
        key = out.getvalue().strip()
        token = ApiToken.objects.get(name="Zapier")
        self.assertNotIn(key, (token.key_hash, token.key_prefix))
        self.assertEqual(self.client.get("/api/me", HTTP_AUTHORIZATION=f"Bearer {key}").json()["username"], "viewer")

    def test_viewer_can_read_but_not_write(self):
        Contact.objects.create(first_name="Sam")
        self.assertEqual(self.call("get", "/contacts", self.viewer).json()["count"], 1)
        response = self.call("post", "/contacts", self.viewer, {"first_name": "Nope"})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.call("delete", f"/companies/{self.company.pk}", self.viewer).status_code, 403)
        self.assertFalse(Contact.objects.filter(first_name="Nope").exists())

    def test_session_auth_enforces_csrf_on_writes(self):
        client = self.client_class(enforce_csrf_checks=True)
        client.force_login(self.admin)
        self.assertEqual(client.get("/api/companies").status_code, 200)
        response = client.post("/api/companies", {"name": "Blocked"}, content_type="application/json")
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Company.objects.filter(name="Blocked").exists())

    def test_create_contact_applies_web_rules(self):
        response = self.call("post", "/contacts", data={"first_name": "Ana", "email": "ana@example.fr", "company": self.company.pk})
        self.assertEqual(response.status_code, 201, response.content)
        body = response.json()
        self.assertEqual((body["location"], body["status"], body["temperature"]), ("FR", "new", "cold"))
        self.assertTrue(Task.objects.filter(contact_id=body["id"], owner=self.admin).exists())

    def test_patch_keeps_unspecified_fields_and_reports_form_errors(self):
        contact = Contact.objects.create(first_name="Sam", last_name="Lee", email="sam@example.com", location="GB", company=self.company)
        response = self.call("patch", f"/contacts/{contact.pk}", data={"job_title": "CTO"})
        self.assertEqual(response.status_code, 200, response.content)
        contact.refresh_from_db()
        self.assertEqual((contact.job_title, contact.last_name, contact.location.code, contact.company), ("CTO", "Lee", "GB", self.company))

        response = self.call("patch", f"/contacts/{contact.pk}", data={"email": "not-an-email", "company": 999999})
        self.assertEqual(response.status_code, 422)
        self.assertEqual({tuple(error["loc"]) for error in response.json()["detail"]}, {("body", "email"), ("body", "company")})

    def test_task_patch_keeps_reminder_state_unless_reminder_changes(self):
        remind_at = timezone.now() + timedelta(days=1)
        task = Task.objects.create(title="Call", owner=self.admin, remind_at=remind_at, reminded_at=timezone.now())
        self.call("patch", f"/tasks/{task.pk}", data={"completed": True})
        task.refresh_from_db()
        self.assertTrue(task.completed)
        self.assertIsNotNone(task.reminded_at)
        self.call("patch", f"/tasks/{task.pk}", data={"remind_at": (remind_at + timedelta(days=1)).isoformat()})
        task.refresh_from_db()
        self.assertIsNone(task.reminded_at)

    def test_deal_defaults_owner_and_filters(self):
        response = self.call("post", "/deals", self.admin, {"name": "Big", "stage": self.stage.pk, "currency": "EUR", "value": "1250.50"})
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual((response.json()["owner"], response.json()["value"], response.json()["status"]), (self.admin.pk, "1250.50", "Active"))
        task = self.call("post", "/tasks", data={"title": "Follow up"}).json()
        self.assertEqual((task["owner"], task["priority"]), (self.admin.pk, "normal"))
        self.assertEqual(self.call("post", "/deals", data={"name": "No currency", "stage": self.stage.pk, "currency": ""}).status_code, 422)
        Deal.objects.create(name="Old", stage=self.stage, owner=self.admin, currency="EUR", archived=True)
        self.assertEqual([d["name"] for d in self.call("get", f"/deals?stage={self.stage.pk}").json()["items"]], ["Big"])
        self.assertEqual(self.call("get", "/deals?archived=true").json()["count"], 2)

    def test_document_items_totals_and_replacement(self):
        payload = {"kind": "quote", "number": "Q-1", "tax_rate": "10", "items": [
            {"description": "Hours", "quantity": "2", "unit_price": "50"},
            {"description": "Setup", "quantity": "1", "unit_price": "100"},
        ]}
        response = self.call("post", "/documents", data=payload)
        self.assertEqual(response.status_code, 201, response.content)
        body = response.json()
        self.assertEqual((body["subtotal"], body["tax"], body["total"], len(body["items"])), ("200.00", "20.00", "220.00", 2))
        self.assertEqual(self.call("post", "/documents", data=payload).status_code, 422)
        bad = self.call("patch", f"/documents/{body['id']}", data={"items": [{"description": "", "quantity": "0", "unit_price": "1"}]})
        self.assertEqual(bad.status_code, 422)
        self.assertEqual(LineItem.objects.filter(document_id=body["id"]).count(), 2)
        response = self.call("patch", f"/documents/{body['id']}", data={"items": [{"description": "Flat", "quantity": "1", "unit_price": "5"}]})
        self.assertEqual(response.json()["total"], "5.50")
        self.assertEqual(LineItem.objects.filter(document_id=body["id"]).count(), 1)

    def test_note_requires_exactly_one_target(self):
        contact = Contact.objects.create(first_name="Sam")
        self.assertEqual(self.call("post", "/notes", data={"body": "Hi"}).status_code, 422)
        response = self.call("post", "/notes", data={"body": "Hi", "contact": contact.pk})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["author"], self.admin.pk)

    def test_funding_dates_and_website_api(self):
        response = self.call("post", "/funding", data={
            "title": "Grant", "start_date": "2027-03-15", "call_website": "https://example.com/grants",
        })
        self.assertEqual(response.status_code, 201, response.content)
        funding_id = response.json()["id"]
        self.assertEqual(response.json()["start_date"], "2027-03-15")
        self.assertEqual(response.json()["call_website"], "https://example.com/grants")
        response = self.call("patch", f"/funding/{funding_id}", data={"title": "Updated"})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["start_date"], "2027-03-15")
        self.assertEqual(response.json()["call_website"], "https://example.com/grants")
        self.assertEqual(self.call("patch", f"/funding/{funding_id}", data={
            "call_website": "javascript:alert(1)",
        }).status_code, 422)
        response = self.call("patch", f"/funding/{funding_id}", data={"start_date": None, "call_website": ""})
        self.assertIsNone(response.json()["start_date"])
        self.assertEqual(response.json()["call_website"], "")

    def test_funding_status_and_completion_api(self):
        response = self.call("post", "/funding", data={"title": "Grant", "status": "won"})
        self.assertEqual(response.status_code, 201, response.content)
        funding_id = response.json()["id"]
        self.assertTrue(response.json()["completed"])
        response = self.call("patch", f"/funding/{funding_id}", data={"status": "proposal"})
        self.assertEqual(response.json()["status"], "proposal")
        self.assertFalse(response.json()["completed"])
        self.assertEqual(self.call("get", "/funding?status=proposal").json()["count"], 1)
        self.assertEqual(self.call("get", "/funding?completed=true").json()["count"], 0)
        response = self.call("patch", f"/funding/{funding_id}", data={"completed": True})
        self.assertEqual(response.json()["status"], "closed")
        self.assertTrue(response.json()["completed"])
        self.assertEqual(self.call("patch", f"/funding/{funding_id}", data={
            "status": "won", "completed": False,
        }).status_code, 422)
        self.assertEqual(self.call("patch", f"/funding/{funding_id}", data={"status": "invalid"}).status_code, 422)
        response = self.call("post", "/funding", data={"title": "Completed", "completed": True})
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()["status"], "closed")

    def test_funding_type_api(self):
        response = self.call("post", "/funding", data={"title": "Grant"})
        self.assertEqual(response.status_code, 201, response.content)
        funding_id = response.json()["id"]
        self.assertEqual(response.json()["type"], "unknown")
        response = self.call("patch", f"/funding/{funding_id}", data={"type": "vc"})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["type"], "vc")
        self.assertEqual(self.call("patch", f"/funding/{funding_id}", data={"type": "invalid"}).status_code, 422)

    def test_funding_notes_api(self):
        funding = FundingOpportunity.objects.create(title="Grant", owner=self.admin)
        other = FundingOpportunity.objects.create(title="Other", owner=self.admin)
        Note.objects.create(author=self.admin, funding=other, body="Other note")
        response = self.call("post", "/notes", data={"body": "Grant note", "funding": funding.pk})
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()["funding"], funding.pk)
        response = self.call("get", f"/notes?funding={funding.pk}")
        self.assertEqual([note["body"] for note in response.json()["items"]], ["Grant note"])
        self.assertEqual(self.call("post", "/notes", data={
            "body": "Invalid", "funding": funding.pk, "company": self.company.pk,
        }).status_code, 422)

    @override_settings(MEDIA_ROOT="/tmp/crm-api-test-media")
    def test_attachment_upload_and_download(self):
        upload = SimpleUploadedFile("notes.txt", b"hello")
        response = self.client.post("/api/attachments", {"title": "Notes", "file": upload, "company": self.company.pk}, **self.headers(self.admin))
        self.assertEqual(response.status_code, 201, response.content)
        download = self.client.get(response.json()["download_url"], **self.headers(self.viewer))
        self.assertEqual(b"".join(download.streaming_content), b"hello")
        bad = self.client.post("/api/attachments", {"title": "Bad", "file": SimpleUploadedFile("x.exe", b"x")}, **self.headers(self.admin))
        self.assertEqual(bad.status_code, 422)


@override_settings(ASSISTANT_ENABLED=True, OLLAMA_URL="http://127.0.0.1:11434", OLLAMA_MODEL="qwen3:4b", OLLAMA_TIMEOUT=5)
class AssistantTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("alex", password="strong-password")
        self.other = get_user_model().objects.create_user("blair", password="strong-password")
        self.client.force_login(self.user)
        self.now = timezone.now()

    def contact(self, name, days_old=90, **fields):
        contact = Contact.objects.create(first_name=name, **fields)
        Contact.objects.filter(pk=contact.pk).update(created_at=self.now - timedelta(days=days_old))
        return contact

    def email(self, contact, days_ago, user=None, direction=EmailActivity.Direction.SENT):
        EmailActivity.objects.create(
            user=user or self.user, contact=contact, subject="Hi", recipient="x@example.com",
            sent_at=self.now - timedelta(days=days_ago), direction=direction,
        )

    def ask(self, prompt, reply=None, **kwargs):
        reply = reply if reply is not None else {"intent": "search_contacts", "params": {"not_emailed_days": 30}}
        with patch("crm.assistant.ollama.chat_json", return_value=reply, **kwargs) as chat, \
                patch("django.utils.timezone.now", return_value=self.now):
            response = self.client.post(reverse("assistant"), {"prompt": prompt})
        return response, chat

    def test_panel_only_shown_when_enabled(self):
        self.assertContains(self.client.get(reverse("dashboard")), 'hx-post="/assistant/"')
        with self.settings(ASSISTANT_ENABLED=False):
            self.assertNotContains(self.client.get(reverse("dashboard")), 'hx-post="/assistant/"')
            response, chat = self.ask("Who is quiet?")
            self.assertEqual(response.status_code, 404)
            chat.assert_not_called()

    def test_requires_login_post_and_csrf(self):
        self.assertEqual(self.client.get(reverse("assistant")).status_code, 405)
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.user)
        self.assertEqual(csrf_client.post(reverse("assistant"), {"prompt": "hi"}).status_code, 403)
        self.client.logout()
        response, chat = self.ask("Who is quiet?")
        self.assertEqual(response.status_code, 302)
        chat.assert_not_called()

    def test_rejects_empty_and_long_prompts_without_calling_model(self):
        for prompt, message in (("  ", "Type a question first."), ("x" * 501, "at most 500 characters")):
            response, chat = self.ask(prompt)
            self.assertContains(response, message)
            chat.assert_not_called()

    def search(self, params, prompt="q"):
        response, _ = self.ask(prompt, {"intent": "search_contacts", "params": params})
        return response

    def found(self, params, prompt="q"):
        return {contact.first_name for contact in self.search(params, prompt).context["contacts"]}

    def test_not_emailed_boundary_order_and_exclusions(self):
        never = self.contact("Never")
        stale = self.contact("Stale")
        self.email(stale, 31)
        at_cutoff = self.contact("AtCutoff")
        self.email(at_cutoff, 30)
        recent = self.contact("Recent")
        self.email(recent, 3)
        other_user = self.contact("OtherUser")
        self.email(other_user, 3, user=self.other)
        received = self.contact("Received")
        self.email(received, 3, direction=EmailActivity.Direction.RECEIVED)
        self.contact("Archived", archived=True)
        self.contact("NewContact", days_old=5)

        response, chat = self.ask(
            "Who haven't I emailed in a month?", {"intent": "search_contacts", "params": {"not_emailed_days": 30}},
        )

        self.assertEqual(chat.call_args.args[0][-1], {"role": "user", "content": "Who haven't I emailed in a month?"})
        context = response.context
        self.assertEqual(context["total"], 4)
        self.assertEqual(context["never_total"], 3)
        self.assertEqual([c.first_name for c in context["contacts"]], ["Never", "OtherUser", "Received", "Stale"])
        self.assertEqual(context["recent_total"], 1)
        self.assertContains(response, reverse("resource_detail", args=["contacts", never.pk]))
        self.assertContains(response, "Not emailed by you since")
        for excluded in ("AtCutoff", "Recent", "Archived", "NewContact"):
            self.assertNotContains(response, f">{excluded}</a>")

    def test_temperature_and_status_filters(self):
        self.contact("Hot", temperature="hot", status="working")
        self.contact("WarmQualified", temperature="warm", status="qualified")
        self.contact("WarmWorking", temperature="warm", status="working")
        self.contact("FreshCold", days_old=29, temperature="cold")
        aged = self.contact("AgedCold", days_old=30, temperature="cold")
        self.contact("WorkingCold", temperature="cold", status="working")
        self.contact("ArchivedHot", temperature="hot", archived=True)

        cases = [
            ({"temperatures": ["Hot", "warm"]}, {"Hot", "WarmQualified", "WarmWorking"}),
            ({"temperatures": ["warm"], "statuses": ["qualified"]}, {"WarmQualified"}),
            ({"temperatures": ["cold"]}, {"FreshCold", "WorkingCold"}),
            ({"temperatures": ["frozen"]}, {"AgedCold"}),
            ({"statuses": ["working"]}, {"Hot", "WarmWorking", "WorkingCold"}),
        ]
        for params, expected in cases:
            with self.subTest(params=params):
                self.assertEqual(self.found(params), expected)
        aged.refresh_from_db()
        self.assertEqual(aged.temperature, "cold")

    def test_filters_combine(self):
        airline = Company.objects.create(name="Thai Airlines")
        tagged = Company.objects.create(name="Lufthansa", tags="Airline")
        match = {"company": airline, "temperature": "hot", "location": "DE", "job_title": "Sales Director"}
        self.contact("Match", **match)
        self.contact("ByCompanyTag", **{**match, "company": tagged})
        self.contact("ByContactTag", **{**match, "company": None, "tags": "VIP, airline"})
        self.contact("Elsewhere", **{**match, "location": "SG"})
        self.contact("Lukewarm", **{**match, "temperature": "warm"})
        self.contact("NoAirline", **{**match, "company": None})
        emailed = self.contact("Emailed", **match)
        self.email(emailed, 2)

        response = self.search({
            "temperatures": ["hot"], "company_or_tag": ["airlines"], "country": "germany",
            "job_title": "director", "not_emailed_days": 30,
            # Unused filters, as models often send them.
            "statuses": [], "name": "", "added_within_days": 0, "added_since": None,
        })

        self.assertEqual(
            {c.first_name for c in response.context["contacts"]}, {"Match", "ByCompanyTag", "ByContactTag"},
        )
        self.assertContains(response, "Country: Germany")
        self.assertEqual(self.found({"job_title": "directors", "country": "SG"}), {"Elsewhere"})

    def test_name_date_added_and_no_filters(self):
        self.contact("Jane", last_name="Doe", days_old=10, location="GB")
        self.contact("Janet", last_name="Smith", days_old=100)
        since = timezone.localdate(self.now - timedelta(days=20)).isoformat()

        self.assertEqual(self.found({"name": "jane doe"}), {"Jane"})
        self.assertEqual(self.found({"added_within_days": 20}), {"Jane"})
        self.assertEqual(self.found({"added_since": since}), {"Jane"})
        self.assertEqual(self.found({"country": "UK"}), {"Jane"})
        response = self.search({})
        self.assertEqual(response.context["total"], 2)
        self.assertContains(response, "All active contacts")

    def test_restores_filters_the_model_drops(self):
        self.contact("Match", temperature="warm", status="qualified", tags="MRO")
        self.contact("WrongTemperature", status="qualified", tags="MRO")
        self.contact("WrongStatus", temperature="warm", tags="MRO")
        self.contact("WrongTag", temperature="warm", status="qualified")

        self.assertEqual(self.found({"statuses": ["qualified"]}, "warm qualified MRO contacts"), {"Match"})

        response = self.search({"temperatures": ["cold"]}, "Who has gone cold?")
        self.assertEqual(response.context["days"], 30)
        self.assertEqual([label for label, _ in response.context["applied"]], ["Not emailed by you since"])

    def test_exclusions_are_refused_rather_than_inverted(self):
        for prompt in ("Contacts that are not cold", "Who isn't qualified?", "Everyone except airlines"):
            with self.subTest(prompt=prompt):
                self.assertContains(self.search({}, prompt), "exclude things yet")
        self.assertContains(self.search({"not_emailed_days": 30}, "Who have I not emailed in a month?"), "found")

    def test_invalid_params_and_unknown_intents(self):
        for params in (
            {"not_emailed_days": 4000}, {"temperatures": ["boiling"]}, {"phone": "missing"},
        ):
            with self.subTest(params=params):
                self.assertContains(self.search(params), "couldn&#x27;t use the details")
        self.assertContains(self.search({"country": "Narnia"}), "don&#x27;t recognise the country")
        for reply in ({"intent": "unsupported", "params": {}}, {"intent": "delete_everything", "params": {}}):
            response, _ = self.ask("Delete all contacts", reply)
            self.assertContains(response, "I can't answer that yet")

    def records(self, intent, prompt, about=""):
        response, chat = self.ask(prompt, {"intent": intent, "about": about})
        self.assertEqual(chat.call_count, 1)
        return response

    def names(self, intent, prompt, about=""):
        return [item["name"] for item in self.records(intent, prompt, about).context["items"]]

    def test_deal_questions(self):
        self.now = timezone.make_aware(datetime(2026, 12, 29, 12))
        today = self.now.date()
        proposal = Stage.objects.get_or_create(name="Proposal")[0]
        won = Stage.objects.get_or_create(name="Won", defaults={"is_closed": True})[0]
        company = Company.objects.create(name="Acme Airlines")

        def deal(name, stage=proposal, value=100, **fields):
            fields.setdefault("expected_expiration", today + timedelta(days=90))
            Deal.objects.create(
                name=name, stage=stage, owner=self.user, value=value, currency=settings.CRM_REPORTING_CURRENCY,
                **fields,
            )

        deal("December", expected_close=date(2026, 12, 31), company=company)
        deal("January", expected_close=date(2027, 1, 5), value=900)
        deal("Signed", stage=won)
        deal("Stale", expected_expiration=today - timedelta(days=1))
        deal("Gone", archived=True)

        self.assertEqual(self.names("search_deals", "How big is the pipeline?"), ["December", "January"])
        self.assertEqual(self.names("search_deals", "Which deals close this month?"), ["December"])
        self.assertEqual(self.names("search_deals", "deals closing next month"), ["January"])
        self.assertEqual(self.names("search_deals", "Our biggest deals"), ["January", "December"])
        self.assertEqual(self.names("search_deals", "Did we win any deals?"), ["Signed"])
        self.assertEqual(self.names("search_deals", "expired deals"), ["Stale"])
        # Soon is this week and next week: 28 Dec to 10 Jan.
        deal("Next Sunday", expected_expiration=date(2027, 1, 10))
        deal("Week after", expected_expiration=date(2027, 1, 11))
        self.assertEqual(
            self.names("search_deals", "Which deals expire soon?", about="expire soon"), ["Next Sunday"],
        )
        Deal.objects.filter(name__in=("Next Sunday", "Week after")).delete()
        # A keyword the user did not type is ignored.
        self.assertEqual(len(self.names("search_deals", "open deals", about="Acme")), 2)
        response = self.records("search_deals", "deals with Acme", about="Acme")
        self.assertEqual(response.context["value"], f"100 {settings.CRM_REPORTING_CURRENCY}")
        self.assertContains(response, "About: Acme")

    def test_task_questions(self):
        self.now = timezone.make_aware(datetime(2026, 12, 29, 12))

        def task(title, days=None, **fields):
            fields.setdefault("owner", self.user)
            due = None if days is None else self.now + timedelta(days=days)
            Task.objects.create(title=title, due_at=due, **fields)

        task("Late", days=-1)
        task("Soon", days=3, priority="high")
        task("Theirs", days=-1, owner=self.other)
        task("Undated")
        task("Done", days=-1, completed=True)
        task("Hidden", days=-1, archived=True)

        cases = [
            ("What are my overdue tasks?", ["Late"]),
            ("overdue tasks", ["Late", "Theirs"]),
            ("tasks due this week", ["Late", "Theirs", "Soon"]),
            ("urgent tasks in the next 2 weeks", ["Soon"]),
            ("completed tasks", ["Done"]),
            ("tasks not completed", ["Late", "Theirs", "Soon", "Undated"]),
        ]
        for prompt, expected in cases:
            with self.subTest(prompt=prompt):
                self.assertEqual(self.names("search_tasks", prompt), expected)

    def test_funding_questions(self):
        def funding(title, **fields):
            FundingOpportunity.objects.create(title=title, owner=self.user, **fields)

        funding("Grant", type="grant", status="exploring", due_at=self.now + timedelta(days=10))
        funding("Fund", type="vc", status="open", due_at=self.now + timedelta(days=60))
        funding("Awarded", type="grant", status="won", completed=True)

        self.assertEqual(self.names("search_funding", "Grants due in the next 30 days"), ["Grant"])
        self.assertEqual(self.names("search_funding", "open VC funding"), ["Fund"])
        self.assertEqual(self.names("search_funding", "What are we exploring?"), ["Grant"])
        self.assertEqual(self.names("search_funding", "funding we have won"), ["Awarded"])

    def test_record_conditions_that_cannot_be_filtered_are_refused(self):
        for intent, prompt, message in (
            ("search_tasks", "Tasks created last week", "can&#x27;t filter by"),
            ("search_deals", "Deals closing in March", "can&#x27;t filter by"),
            ("search_deals", "Deals over 50000", "filter by amount"),
            ("search_funding", "funding that is not a grant", "exclude things yet"),
        ):
            with self.subTest(prompt=prompt):
                self.assertContains(self.records(intent, prompt), message)

    def test_ollama_errors_are_shown(self):
        with self.settings(OLLAMA_URL="http://127.0.0.1:9"):
            response = self.client.post(reverse("assistant"), {"prompt": "Who is quiet?"})
        self.assertContains(response, "Check that Ollama is running")
        with patch("urllib.request.urlopen", return_value=BytesIO(b'{"message": {"content": "not json"}}')):
            response = self.client.post(reverse("assistant"), {"prompt": "Who is quiet?"})
        self.assertContains(response, "unexpected response")
