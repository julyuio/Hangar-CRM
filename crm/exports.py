from datetime import date, datetime, time
from decimal import Decimal
from io import BytesIO

from django.contrib.auth import get_user_model
from openpyxl import Workbook
from openpyxl.styles import Font

from .models import (
    Attachment, Company, Contact, DashboardSnapshot, Deal, EmailActivity,
    EmailTemplate, ExchangeRate, FundingOpportunity, LineItem, Note, SalesDocument, Stage, Task,
)


class ExportError(ValueError):
    pass


def export_all_data():
    Contact.apply_temperature_aging()
    workbook = Workbook()
    workbook.remove(workbook.active)
    tables = [
        ("Contacts", Contact),
        ("Companies", Company),
        ("Deals", Deal),
        ("Tasks", Task),
        ("Funding opportunities", FundingOpportunity),
        ("Notes", Note),
        ("Email templates", EmailTemplate),
        ("Email activity", EmailActivity),
        ("Sales documents", SalesDocument),
        ("Line items", LineItem),
        ("Attachments", Attachment),
        ("Stages", Stage),
        ("Exchange rates", ExchangeRate),
        ("Dashboard history", DashboardSnapshot),
    ]
    datasets = [
        (title, model, [field.attname for field in model._meta.concrete_fields])
        for title, model in tables
    ]
    datasets.append((
        "Users", get_user_model(),
        ["id", "username", "first_name", "last_name", "email", "is_active", "is_staff"],
    ))
    for title, model, fields in datasets:
        sheet = workbook.create_sheet(title)
        sheet.append(fields)
        for cell in sheet[1]:
            cell.font = Font(bold=True)
        sheet.freeze_panes = "A2"
        for row_number, row in enumerate(
            model.objects.order_by("pk").values_list(*fields).iterator(), start=2
        ):
            if row_number > 1_048_576:
                raise ExportError(f"The {title} sheet exceeds Excel's row limit.")
            for column, value in enumerate(row, start=1):
                if isinstance(value, (datetime, date, time)):
                    value = value.isoformat()
                elif isinstance(value, Decimal):
                    value = str(value)
                elif isinstance(value, int) and not isinstance(value, bool) and abs(value) >= 10**15:
                    value = str(value)
                if isinstance(value, str) and len(value) > 32_767:
                    raise ExportError(f"A value in {title} exceeds Excel's cell text limit.")
                cell = sheet.cell(row=row_number, column=column, value=value)
                if isinstance(value, str):
                    cell.data_type = "s"
        sheet.auto_filter.ref = sheet.dimensions
    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    return output
