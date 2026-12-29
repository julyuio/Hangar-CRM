from datetime import timedelta
from decimal import Decimal
import re
from xml.sax.saxutils import escape

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.decorators import permission_required
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.db.models import F, Q
from django.http import FileResponse, Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST
from django.views.decorators.http import require_GET
from django.views.decorators.http import require_http_methods
from django.views.decorators.cache import never_cache
from openpyxl.utils.exceptions import IllegalCharacterError
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from . import mailbox
from .currency import pipeline_total
from .exports import ExportError, export_all_data
from .forms import (
    AttachmentForm, CompanyForm, ComposeForm, ContactForm, ContactInlineForm, DealForm, DocumentForm, MailConnectForm,
    EmailTemplateForm, FundingInlineForm, FundingOpportunityForm, FundingStatusForm, LineItemFormSet, MultiContactComposeForm, NoteForm,
    OwnerDateFilter, TaskForm,
)
from .models import (
    Attachment, Company, Contact, DashboardSnapshot, Deal, EmailActivity, EmailTemplate, Note,
    FundingOpportunity, MailAccount, SalesDocument, Stage, Task,
)

RESOURCES = {
    "contacts": (Contact, ContactForm, "Contacts"),
    "companies": (Company, CompanyForm, "Companies"),
    "deals": (Deal, DealForm, "Deals"),
    "tasks": (Task, TaskForm, "Tasks"),
    "funding": (FundingOpportunity, FundingOpportunityForm, "Funding opportunities"),
    "templates": (EmailTemplate, EmailTemplateForm, "Email templates"),
}
SEARCH_FIELDS = {
    "contacts": ["first_name", "last_name", "email", "company__name", "company__tags", "original_source", "status", "temperature", "tags"],
    "companies": ["name", "email", "tags"],
    "deals": ["name", "company__name", "contact__first_name", "contact__last_name"],
    "tasks": ["title", "description"],
    "funding": ["title", "description"],
    "templates": ["name", "subject"],
}
CONTACT_SORT_COLUMNS = (
    ("name", "Name", lambda contact: str(contact)),
    ("company", "Company", lambda contact: str(contact.company) if contact.company else ""),
    ("location", "Location", lambda contact: contact.location.name if contact.location else ""),
    ("original_source", "Original source", lambda contact: contact.get_original_source_display()),
    ("status", "Status", lambda contact: contact.get_status_display()),
    ("temperature", "Temperature", lambda contact: contact.effective_temperature),
    ("tags", "Tags", lambda contact: contact.tags),
)
TASK_SORT_COLUMNS = (
    ("title", "Task", ("title",)),
    ("contact", "Contact", ("contact__first_name", "contact__last_name")),
    ("owner", "Owner", ("owner__username",)),
    ("due", "Due", ("due_at",)),
    ("priority", "Priority", ("priority",)),
    ("status", "Status", ("completed",)),
)
FUNDING_SORT_COLUMNS = (
    ("title", "Opportunity", ("title",)),
    ("contact", "Contact", ("contact__first_name", "contact__last_name")),
    ("owner", "Owner", ("owner__username",)),
    ("due", "Due", ("due_at",)),
    ("priority", "Priority", ("priority",)),
    ("status", "Status", ("status",)),
)


def resource_info(resource):
    if resource not in RESOURCES:
        raise Http404
    return RESOURCES[resource]


@login_required
@require_GET
@never_cache
def export_data(request):
    if not request.user.is_staff:
        raise PermissionDenied
    try:
        output = export_all_data()
    except (ExportError, IllegalCharacterError) as exc:
        messages.error(request, f"Data export failed: {exc}")
        return redirect("dashboard")
    return FileResponse(
        output, as_attachment=True,
        filename=f"hangar-crm-{timezone.now():%Y-%m-%d-%H%M%S}.xlsx",
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


def related_from_query(request, relation):
    related_id = request.GET.get(relation)
    if not related_id:
        return None
    if not related_id.isdigit():
        raise Http404
    model = {"contact": Contact, "deal": Deal}[relation]
    return get_object_or_404(model, pk=related_id)


def dashboard_graph(snapshots, field, today, currency=None):
    start = today - timedelta(days=29)
    values = []
    for snapshot in snapshots:
        value = getattr(snapshot, field)
        if value is not None and (currency is None or snapshot.reporting_currency == currency):
            values.append((snapshot.date, Decimal(value)))
    if not values:
        return {"points": [], "lines": []}

    low = min(value for _, value in values)
    high = max(value for _, value in values)
    points = []
    lines = []
    for day, value in values:
        x = round(4 + (day - start).days * 292 / 29, 2)
        y = round(48 - float((value - low) / (high - low)) * 40, 2) if high != low else 48
        point = {"x": x, "y": y, "date": day, "value": value}
        if points and day - points[-1]["date"] == timedelta(days=1):
            lines.append({"start": points[-1], "end": point})
        points.append(point)
    return {"points": points, "lines": lines}


@login_required
def dashboard(request):
    today = timezone.localdate()
    open_deals = Deal.objects.filter(stage__is_closed=False, archived=False).filter(
        Q(expected_expiration__isnull=True) | Q(expected_expiration__gte=today)
    )
    total, missing_currencies = pipeline_total(open_deals, settings.CRM_REPORTING_CURRENCY)
    tasks = Task.objects.filter(completed=False, archived=False, owner=request.user).order_by(
        F("due_at").asc(nulls_last=True), "-created_at"
    )
    funding = FundingOpportunity.objects.filter(completed=False, archived=False).select_related(
        "company", "contact"
    ).order_by(F("due_at").asc(nulls_last=True), "-created_at", "-pk")
    contacts = Contact.objects.filter(archived=False)
    contact_count = contacts.count()
    new_contact_count = contacts.filter(created_at__year=today.year, created_at__month=today.month).count()
    deal_count = open_deals.count()
    task_count = tasks.count()
    DashboardSnapshot.objects.update_or_create(
        user=request.user, date=today,
        defaults={
            "contact_count": contact_count, "deal_count": deal_count, "task_count": task_count,
            "pipeline_total": str(total) if total is not None else None,
            "reporting_currency": settings.CRM_REPORTING_CURRENCY,
        },
    )
    snapshots = list(DashboardSnapshot.objects.filter(
        user=request.user, date__range=(today - timedelta(days=29), today),
    ).order_by("date"))
    graphs = {
        field: dashboard_graph(snapshots, field, today, settings.CRM_REPORTING_CURRENCY if field == "pipeline_total" else None)
        for field in ("contact_count", "deal_count", "pipeline_total", "task_count")
    }
    return render(request, "crm/dashboard.html", {
        "contact_count": contact_count,
        "new_contact_count": new_contact_count,
        "deal_count": deal_count,
        "pipeline_total": total,
        "reporting_currency": settings.CRM_REPORTING_CURRENCY,
        "missing_currencies": missing_currencies,
        "task_count": task_count,
        "tasks": tasks[:6],
        "deals": open_deals.select_related("company", "stage", "owner")[:6],
        "funding_opportunities": funding[:6],
        "today": timezone.now(),
        "graphs": graphs,
    })


@login_required
def resource_list(request, resource):
    if resource == "contacts":
        Contact.apply_temperature_aging()
    model, _, title = resource_info(resource)
    records = model.objects.all()
    if resource == "deals":
        records = records.select_related("stage", "company", "owner")
    elif resource in ("tasks", "funding"):
        records = records.select_related("contact", "owner")
    if resource in ("contacts", "companies", "deals", "tasks", "funding") and request.GET.get("archived") != "1":
        records = records.filter(archived=False)
    query = request.GET.get("q", "").strip()
    if query:
        condition = Q()
        for field in SEARCH_FIELDS[resource]:
            condition |= Q(**{f"{field}__icontains": query})
        records = records.filter(condition)
    if resource == "deals" and request.GET.get("stage", "").isdigit():
        records = records.filter(stage_id=request.GET["stage"])
    if resource == "tasks" and request.GET.get("status") in ("open", "completed"):
        records = records.filter(completed=request.GET["status"] == "completed")
    if resource == "funding" and request.GET.get("status") in FundingOpportunity.Status.values:
        records = records.filter(status=request.GET["status"])
    filters = OwnerDateFilter(request.GET) if resource in ("tasks", "funding", "deals") else None
    if filters and filters.is_valid():
        if filters.cleaned_data["owner"]:
            records = records.filter(owner=filters.cleaned_data["owner"])
        date_field = "due_at__date" if resource in ("tasks", "funding") else "expected_close"
        if filters.cleaned_data["date_from"]:
            records = records.filter(**{f"{date_field}__gte": filters.cleaned_data["date_from"]})
        if filters.cleaned_data["date_to"]:
            records = records.filter(**{f"{date_field}__lte": filters.cleaned_data["date_to"]})
    sort = ""
    contact_filter = ""
    contact_sort_columns = []
    task_sort_columns = []
    funding_sort_columns = []
    if resource == "contacts":
        records = records.select_related("company").order_by("-created_at", "-pk")
        requested_sort = request.GET.get("sort", "")
        sort_key = requested_sort.removeprefix("-")
        sort_functions = {key: get_value for key, _, get_value in CONTACT_SORT_COLUMNS}
        if sort_key in sort_functions:
            contact_filter = "—" if request.GET.get("filter") == "—" else ""
            sort = sort_key if contact_filter else requested_sort
            records = sorted(
                records,
                key=lambda contact: (sort_functions[sort_key](contact).casefold(), contact.pk),
                reverse=sort.startswith("-"),
            )
            if contact_filter:
                get_value = sort_functions[sort_key]
                records = [
                    contact for contact in records
                    if (contact.effective_temperature_display if sort_key == "temperature" else get_value(contact))
                    not in ("", "—")
                ]
        contact_sort_columns = [
            {
                "key": key,
                "label": label,
                "next_sort": f"-{key}" if sort == key and not contact_filter else key,
                "next_filter": "—" if sort == f"-{key}" and not contact_filter else None,
                "filtered": sort == key and bool(contact_filter),
                "direction": "ascending" if sort == key else "descending" if sort == f"-{key}" else "",
            }
            for key, label, _ in CONTACT_SORT_COLUMNS
        ]
    elif resource in ("tasks", "funding"):
        requested_sort = request.GET.get("sort", "")
        sort_key = requested_sort.removeprefix("-")
        sort_columns = TASK_SORT_COLUMNS if resource == "tasks" else FUNDING_SORT_COLUMNS
        task_sort_fields = {key: fields for key, _, fields in sort_columns}
        if sort_key in task_sort_fields:
            sort = requested_sort
            descending = sort.startswith("-")
            fields = task_sort_fields[sort_key]
            records = records.order_by(
                *(f"{'-' if descending else ''}{field}" for field in fields),
                "-pk",
            )
        sort_column_context = [
            {
                "key": key,
                "label": label,
                "next_sort": f"-{key}" if sort == key else key,
                "direction": "ascending" if sort == key else "descending" if sort == f"-{key}" else "",
            }
            for key, label, _ in sort_columns
        ]
        if resource == "tasks":
            task_sort_columns = sort_column_context
        else:
            funding_sort_columns = sort_column_context
    context = {"resource": resource, "title": title, "records": records, "query": query,
               "filters": filters, "task_sort_columns": task_sort_columns,
               "funding_sort_columns": funding_sort_columns,
               "funding_statuses": FundingOpportunity.Status.choices if resource == "funding" else [],
               "sort": sort, "contact_filter": contact_filter, "contact_sort_columns": contact_sort_columns,
               "can_create": request.user.has_perm(f"crm.add_{model._meta.model_name}"),
               "can_bulk_contacts": resource == "contacts" and (
                   request.user.has_perm("crm.change_contact") or request.user.has_perm("crm.delete_contact")
               ),
               "can_bulk_companies": resource == "companies" and (
                   request.user.has_perm("crm.change_company") or request.user.has_perm("crm.delete_company")
               ),
               "can_bulk_deals": resource == "deals" and (
                   request.user.has_perm("crm.change_deal") or request.user.has_perm("crm.delete_deal")
               ),
               "can_bulk_tasks": resource == "tasks" and (
                   request.user.has_perm("crm.change_task") or request.user.has_perm("crm.delete_task")
               ),
               "can_bulk_funding": resource == "funding" and (
                   request.user.has_perm("crm.change_fundingopportunity") or
                   request.user.has_perm("crm.delete_fundingopportunity")
               ),
               "bulk_item_name": {
                   "contacts": "contact", "companies": "company", "deals": "deal", "tasks": "task",
                   "funding": "funding opportunity",
               }.get(resource, "record"),
               "bulk_action_url": reverse({
                   "contacts": "contact_bulk_action",
                   "companies": "company_bulk_action",
                   "deals": "deal_bulk_action",
                   "tasks": "task_bulk_action",
                   "funding": "funding_bulk_action",
               }[resource]) if resource in ("contacts", "companies", "deals", "tasks", "funding") else "",
               "contact_temperatures": Contact.Temperature.choices if resource == "contacts" else [],
               "contact_statuses": Contact.Status.choices if resource == "contacts" else [],
               "stages": Stage.objects.all() if resource == "deals" else []}
    template = "crm/partials/resource_table.html" if request.headers.get("HX-Request") == "true" else "crm/resource_list.html"
    return render(request, template, context)


@login_required
@require_POST
def contact_bulk_action(request):
    return resource_bulk_action(
        request, Contact, "contacts", "contact",
        allowed_actions=("archive", "delete", "temperature", "status"),
    )


@login_required
@require_POST
def company_bulk_action(request):
    return resource_bulk_action(request, Company, "companies", "company")


@login_required
@require_POST
def deal_bulk_action(request):
    return resource_bulk_action(request, Deal, "deals", "deal", allowed_actions=("archive", "delete", "stage"))


@login_required
@require_POST
def task_bulk_action(request):
    return resource_bulk_action(
        request, Task, "tasks", "task", allowed_actions=("archive", "complete", "delete")
    )


@login_required
@require_POST
def funding_bulk_action(request):
    return resource_bulk_action(
        request, FundingOpportunity, "funding", "funding opportunity",
        allowed_actions=("archive", "complete", "delete"),
    )


def resource_bulk_action(request, model, resource, item_name, allowed_actions=("archive", "delete")):
    action = request.POST.get("action")
    stage_id = None
    if resource == "deals" and action and action.startswith("stage:"):
        stage_id = action.removeprefix("stage:")
        action = "stage"
    if action not in allowed_actions:
        messages.error(request, f"Choose a valid {item_name} action.")
        return redirect("resource_list", resource=resource)
    permission = f"crm.delete_{model._meta.model_name}" if action == "delete" else f"crm.change_{model._meta.model_name}"
    if not request.user.has_perm(permission):
        raise PermissionDenied

    stage = None
    if action == "stage":
        if not stage_id or not re.fullmatch(r"[0-9]{1,19}", stage_id) or int(stage_id) > 2**63 - 1:
            messages.error(request, "Choose a valid deal stage.")
            return redirect("resource_list", resource=resource)
        stage = Stage.objects.filter(pk=int(stage_id)).first()
        if stage is None:
            messages.error(request, "The selected deal stage no longer exists. Please choose it again.")
            return redirect("resource_list", resource=resource)

    value = None
    if action in ("temperature", "status"):
        value = request.POST.get(action)
        choices = Contact.Temperature.values if action == "temperature" else Contact.Status.values
        if value not in choices:
            messages.error(request, f"Choose a valid contact {action}.")
            return redirect("resource_list", resource=resource)

    raw_ids = request.POST.getlist(resource)
    if not raw_ids:
        messages.error(request, f"Select at least one {item_name}.")
        return redirect("resource_list", resource=resource)
    if any(not value.isascii() or not value.isdecimal() or len(value) > 19 or int(value) > 2**63 - 1 for value in raw_ids):
        messages.error(request, f"Invalid {item_name} selection.")
        return redirect("resource_list", resource=resource)
    ids = {int(value) for value in raw_ids}
    records = model.objects.filter(pk__in=ids)
    if records.count() != len(ids):
        messages.error(request, f"Some selected {resource} no longer exist. Please select them again.")
        return redirect("resource_list", resource=resource)
    if action == "archive":
        count = records.filter(archived=False).update(archived=True)
        messages.success(request, f"Archived {count} {item_name if count == 1 else resource}.")
    elif action == "complete":
        if resource == "funding":
            count = records.filter(completed=False).update(
                status=FundingOpportunity.Status.CLOSED, completed=True,
            )
            messages.success(request, f"Marked {count} {'funding opportunity' if count == 1 else 'funding opportunities'} completed.")
        else:
            count = records.filter(completed=False).update(completed=True)
            messages.success(request, f"Marked {count} {'task' if count == 1 else 'tasks'} completed.")
    elif action == "stage":
        count = records.exclude(stage=stage).update(stage=stage)
        messages.success(request, f"Moved {count} {'deal' if count == 1 else 'deals'} to {stage}.")
    elif action in ("temperature", "status"):
        with transaction.atomic():
            count = records.exclude(**{action: value}).update(**{action: value})
            if action == "status" and value == Contact.Status.NEW:
                records.filter(temperature="").update(temperature=Contact.Temperature.COLD)
        messages.success(request, f"Updated {action} for {count} {item_name if count == 1 else resource}.")
    elif request.POST.get("confirm") != "delete":
        context = {resource: records}
        template_name = "crm/fundingopportunity_bulk_delete.html" if resource == "funding" else f"crm/{item_name}_bulk_delete.html"
        return render(request, template_name, context)
    else:
        count = records.count()
        records.delete()
        messages.success(request, f"Deleted {count} {item_name if count == 1 else resource}.")
    return redirect("resource_list", resource=resource)


@login_required
def resource_form(request, resource, pk=None):
    model, form_class, title = resource_info(resource)
    action = "change" if pk else "add"
    if not request.user.has_perm(f"crm.{action}_{model._meta.model_name}"):
        raise PermissionDenied
    instance = get_object_or_404(model, pk=pk) if pk else None
    initial = {"owner": request.user} if resource in ("tasks", "funding", "deals") else {}
    if resource == "contacts" and not pk:
        initial["temperature"] = Contact.Temperature.COLD
    related = {}
    if resource in ("tasks", "funding", "deals") and not pk:
        for relation in (("contact", "deal") if resource in ("tasks", "funding") else ("contact",)):
            record = related_from_query(request, relation)
            if record:
                initial[relation] = related[relation] = record
                if resource in ("tasks", "funding") and relation == "contact" and record.company_id:
                    initial["company"] = record.company
    form_kwargs = {"instance": instance, "initial": initial}
    if resource == "contacts":
        form_kwargs["can_add_company"] = request.user.has_perm("crm.add_company")
    form = form_class(request.POST or None, **form_kwargs)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            if resource == "contacts":
                instance = form.save(commit=False)
                if request.POST.get("company") == "__new__":
                    instance.company = Company.objects.create(name=form.cleaned_data["new_company"])
                instance.save()
                form.save_m2m()
                if not pk:
                    Task.objects.create(
                        title=f"Contact {instance}"[:200], owner=request.user, contact=instance,
                        due_at=timezone.localtime(timezone.now()) + timedelta(days=1),
                    )
            else:
                instance = form.save()
        messages.success(request, "Saved successfully.")
        for relation, record in related.items():
            if getattr(instance, f"{relation}_id") == record.pk:
                return redirect("resource_detail", resource=f"{relation}s", pk=record.pk)
        return redirect("resource_detail", resource=resource, pk=instance.pk)
    return render(request, "crm/form.html", {"form": form, "resource": resource, "title": f'{"Edit" if pk else "New"} {model._meta.verbose_name}',
                                              "back_url": reverse("resource_list", args=[resource])})


@login_required
def resource_detail(request, resource, pk):
    if resource == "contacts":
        Contact.apply_temperature_aging()
    model, _, title = resource_info(resource)
    record = get_object_or_404(model, pk=pk)
    context = {"resource": resource, "record": record, "title": title, "note_form": NoteForm(),
               "can_edit": request.user.has_perm(f"crm.change_{model._meta.model_name}")}
    if resource in ("contacts", "companies", "deals"):
        relation = {"contacts": "contact", "companies": "company", "deals": "deal"}[resource]
        context.update({
            "relation_param": relation,
            "notes": Note.objects.filter(**{relation: record}).select_related("author"),
            "related_tasks": Task.objects.filter(**{relation: record}, archived=False),
            "attachments": Attachment.objects.filter(**{relation: record}),
            "documents": SalesDocument.objects.filter(**{relation: record}),
        })
        if resource == "contacts":
            context["emails"] = EmailActivity.objects.filter(contact=record)
            context["related_deals"] = Deal.objects.filter(contact=record, archived=False).select_related("stage")
        if resource == "companies":
            context["contacts"] = Contact.objects.filter(company=record, archived=False)
    elif resource == "funding":
        context["notes"] = Note.objects.filter(funding=record).select_related("author")
        context["emails"] = EmailActivity.objects.filter(funding=record)
    return render(request, "crm/resource_detail.html", context)


@require_http_methods(["GET", "POST"])
def contact_inline_field(request, pk, field_name):
    if not request.user.is_authenticated:
        if request.headers.get("HX-Request") == "true":
            return HttpResponse("Your session has expired. Reload the page to sign in.", status=401)
        return redirect_to_login(request.get_full_path())
    if not request.user.has_perm("crm.change_contact"):
        raise PermissionDenied
    if field_name not in ContactInlineForm.Meta.fields:
        raise Http404
    record = get_object_or_404(Contact, pk=pk)
    if request.method == "GET" and request.GET.get("display") == "1":
        return render(request, "crm/partials/contact_detail_field.html", {
            "record": record, "field_name": field_name, "can_edit": True,
        })

    form = ContactInlineForm(field_name, request.POST if request.method == "POST" else None, instance=record)
    if request.method == "POST" and field_name not in request.POST:
        form.add_error(field_name, "Submit a value for this field.")
    if request.method == "POST" and form.is_valid():
        old_temperature = record.temperature
        record = form.save(commit=False)
        update_fields = [field_name]
        if record.status == Contact.Status.NEW and not record.temperature:
            record.temperature = Contact.Temperature.COLD
            if field_name != "temperature":
                update_fields.append("temperature")
        record.save(update_fields=update_fields)
        return render(request, "crm/partials/contact_detail_saved.html", {
            "record": record, "field_name": field_name, "can_edit": True,
            "temperature_changed": field_name != "temperature" and record.temperature != old_temperature,
        })
    return render(request, "crm/partials/contact_detail_editor.html", {
        "record": record, "field_name": field_name, "form": form, "field": form[field_name],
    })


@require_http_methods(["GET", "POST"])
def funding_inline_field(request, pk, field_name):
    if not request.user.is_authenticated:
        if request.headers.get("HX-Request") == "true":
            return HttpResponse("Your session has expired. Reload the page to sign in.", status=401)
        return redirect_to_login(request.get_full_path())
    if not request.user.has_perm("crm.change_fundingopportunity"):
        raise PermissionDenied
    if field_name not in FundingInlineForm.Meta.fields:
        raise Http404
    record = get_object_or_404(FundingOpportunity, pk=pk)
    if request.method == "GET" and request.GET.get("display") == "1":
        return render(request, "crm/partials/funding_detail_field.html", {
            "record": record, "field_name": field_name, "can_edit": True,
        })

    form = FundingInlineForm(field_name, request.POST if request.method == "POST" else None, instance=record)
    if request.method == "POST" and field_name not in request.POST:
        form.add_error(field_name, "Submit a value for this field.")
    if request.method == "POST" and form.is_valid():
        record = form.save(commit=False)
        update_fields = [field_name]
        if field_name == "remind_at" and "remind_at" in form.changed_data:
            update_fields.append("reminded_at")
        record.save(update_fields=update_fields)
        return render(request, "crm/partials/funding_detail_saved.html", {
            "record": record, "field_name": field_name, "can_edit": True,
        })
    return render(request, "crm/partials/funding_detail_editor.html", {
        "record": record, "field_name": field_name, "form": form, "field": form[field_name],
    })


@login_required
@permission_required("crm.add_note", raise_exception=True)
@require_POST
def add_note(request, resource, pk):
    if resource not in ("contacts", "companies", "deals", "funding"):
        raise Http404
    model, _, _ = resource_info(resource)
    record = get_object_or_404(model, pk=pk)
    form = NoteForm(request.POST)
    if form.is_valid():
        note = form.save(commit=False)
        note.author = request.user
        setattr(note, {"contacts": "contact", "companies": "company", "deals": "deal", "funding": "funding"}[resource], record)
        note.save()
        messages.success(request, "Note added.")
    else:
        messages.error(request, "A note cannot be empty.")
    return redirect("resource_detail", resource=resource, pk=pk)


@login_required
@permission_required("crm.change_task", raise_exception=True)
@require_POST
def toggle_task(request, pk):
    task = get_object_or_404(Task, pk=pk)
    task.completed = not task.completed
    task.save(update_fields=["completed"])
    return redirect("resource_list", resource="tasks")


@login_required
@permission_required("crm.change_fundingopportunity", raise_exception=True)
@require_POST
def toggle_funding(request, pk):
    opportunity = get_object_or_404(FundingOpportunity, pk=pk)
    opportunity.status = FundingOpportunity.Status.OPEN if opportunity.completed else FundingOpportunity.Status.CLOSED
    opportunity.save(update_fields=["status"])
    return redirect("resource_list", resource="funding")


@login_required
@permission_required("crm.change_fundingopportunity", raise_exception=True)
@require_POST
def funding_status(request, pk):
    opportunity = get_object_or_404(FundingOpportunity, pk=pk)
    form = FundingStatusForm(request.POST, instance=opportunity)
    if form.is_valid():
        opportunity = form.save(commit=False)
        opportunity.save(update_fields=["status"])
        messages.success(request, "Status updated.")
    else:
        messages.error(request, "Choose a valid funding status.")
    return redirect("resource_detail", resource="funding", pk=pk)


@login_required
def document_list(request):
    records = SalesDocument.objects.select_related("company", "contact").all()
    query = request.GET.get("q", "").strip()
    if query:
        records = records.filter(Q(number__icontains=query) | Q(company__name__icontains=query))
    return render(request, "crm/document_list.html", {"records": records, "query": query})


@login_required
def document_form(request, pk=None):
    if not request.user.has_perm(f"crm.{'change' if pk else 'add'}_salesdocument"):
        raise PermissionDenied
    document = get_object_or_404(SalesDocument, pk=pk) if pk else SalesDocument()
    initial = {}
    if not pk:
        for relation in ("contact", "deal"):
            record = related_from_query(request, relation)
            if record:
                initial[relation] = record
    form = DocumentForm(request.POST or None, instance=document, initial=initial)
    formset = LineItemFormSet(request.POST or None, instance=document)
    if request.method == "POST" and form.is_valid() and formset.is_valid():
        try:
            with transaction.atomic():
                document = form.save()
                formset.instance = document
                formset.save()
        except IntegrityError:
            if SalesDocument.objects.filter(number=form.cleaned_data["number"]).exclude(pk=document.pk).exists():
                form.add_error("number", "This number is already in use. Choose another number.")
            else:
                raise
        else:
            messages.success(request, "Document saved.")
            return redirect("document_detail", pk=document.pk)
    return render(request, "crm/document_form.html", {
        "form": form, "formset": formset, "document": document,
        "quote_suggestion": suggest_quote_number() if not pk else "",
    })


def suggest_quote_number():
    highest = 0
    for number in SalesDocument.objects.filter(number__startswith="Q-").values_list("number", flat=True):
        match = re.fullmatch(r"Q-(\d+)", number)
        if match:
            highest = max(highest, int(match.group(1)))
    return f"Q-{highest + 1:06d}"


@login_required
def document_detail(request, pk):
    return render(request, "crm/document_detail.html", {
        "document": get_object_or_404(SalesDocument.objects.prefetch_related("items"), pk=pk)
    })


@login_required
def document_pdf(request, pk):
    document = get_object_or_404(SalesDocument.objects.prefetch_related("items"), pk=pk)
    response = HttpResponse(content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="document-{document.pk}.pdf"'
    styles = getSampleStyleSheet()
    text = lambda value: Paragraph(escape(str(value)).replace("\n", "<br/>"), styles["BodyText"])
    story = [
        Paragraph(escape(str(document)), styles["Title"]), Spacer(1, 16),
        text(f"To: {document.company or document.contact or '-'}"),
        text(f"Issued: {document.issue_date}    Due: {document.due_date or '-'}"),
        text(f"Status: {document.get_status_display()}"), Spacer(1, 20),
    ]
    rows = [[text("Description"), text("Quantity"), text("Unit price"), text("Total")]]
    for item in document.items.all():
        rows.append([text(item.description), text(item.quantity), text(item.unit_price), text(item.total)])
    table = Table(rows, colWidths=[230, 65, 85, 85], repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#edf3ee")),
        ("LINEBELOW", (0, 0), (-1, -1), 0.3, colors.lightgrey),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
    ]))
    story.extend([table, Spacer(1, 20), text(f"Subtotal: {document.subtotal}"),
                  text(f"Tax ({document.tax_rate}%): {document.tax}"),
                  text(f"Total: {document.total}")])
    if document.notes:
        story.extend([Spacer(1, 20), text(document.notes)])
    SimpleDocTemplate(response, pagesize=A4).build(story)
    return response


@login_required
def attachment_list(request):
    return render(request, "crm/attachment_list.html", {"attachments": Attachment.objects.select_related("uploaded_by")})


@login_required
@permission_required("crm.add_attachment", raise_exception=True)
def attachment_create(request):
    related = {}
    for relation in ("contact", "deal"):
        record = related_from_query(request, relation)
        if record:
            related[relation] = record
    form = AttachmentForm(request.POST or None, request.FILES or None, initial=related)
    if request.method == "POST" and form.is_valid():
        attachment = form.save(commit=False)
        attachment.uploaded_by = request.user
        attachment.save()
        messages.success(request, "File uploaded.")
        for relation, record in related.items():
            if getattr(attachment, f"{relation}_id") == record.pk:
                return redirect("resource_detail", resource=f"{relation}s", pk=record.pk)
        return redirect("attachment_list")
    return render(request, "crm/form.html", {"form": form, "title": "Upload a file", "back_url": reverse("attachment_list")})


@login_required
def attachment_download(request, pk):
    attachment = get_object_or_404(Attachment, pk=pk)
    try:
        return FileResponse(attachment.file.open("rb"), as_attachment=True, filename=attachment.file.name.rsplit("/", 1)[-1])
    except FileNotFoundError as exc:
        raise Http404("File not found.") from exc


def email_initial(request):
    initial = {}
    contact_id = request.GET.get("contact", "")
    template_id = request.GET.get("template", "")
    contact = get_object_or_404(Contact, pk=contact_id) if contact_id.isdigit() else None
    template = get_object_or_404(EmailTemplate, pk=template_id) if template_id.isdigit() else None
    if contact:
        initial.update({"contact": contact, "recipient": contact.email})
    if template:
        values = {"first_name": contact.first_name if contact else "",
                  "last_name": contact.last_name if contact else "",
                  "company": str(contact.company) if contact and contact.company else ""}
        for field in ("subject", "body"):
            text = getattr(template, field)
            for key, value in values.items():
                text = text.replace("{" + key + "}", value)
            initial[field] = text
    return initial


@login_required
@permission_required("crm.add_emailactivity", raise_exception=True)
@never_cache
def email_compose(request):
    funding_id = request.GET.get("funding", "")
    if funding_id and (
        not funding_id.isascii() or not funding_id.isdecimal()
        or len(funding_id) > 19 or int(funding_id) > 2**63 - 1
    ):
        raise Http404
    funding = get_object_or_404(FundingOpportunity, pk=funding_id) if funding_id else None
    form = ComposeForm(request.POST or None, initial=email_initial(request))
    contacts = Contact.objects.filter(archived=False)
    if funding and funding.contact_id:
        contacts = Contact.objects.filter(Q(archived=False) | Q(pk=funding.contact_id))
        form.fields["contact"].queryset = contacts
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            mailbox.send(request.user, data["recipient"], data["subject"], data["body"])
        except mailbox.MailError as exc:
            messages.error(request, str(exc))
        else:
            EmailActivity.objects.create(user=request.user, contact=data["contact"],
                                         funding=funding, subject=data["subject"], body=data["body"],
                                         recipient=data["recipient"])
            messages.success(request, "Email submitted to the mail server.")
            return redirect("outlook_inbox")
    return render(request, "crm/compose.html", {"form": form, "templates": EmailTemplate.objects.all(),
                                                  "contacts": contacts, "funding": funding})


def personalize_email(text, contact):
    values = {
        "first_name": contact.first_name,
        "last_name": contact.last_name,
        "company": str(contact.company) if contact.company else "",
    }
    return re.sub(r"\{(first_name|last_name|company)\}", lambda match: values[match.group(1)], text)


@login_required
@permission_required("crm.add_emailactivity", raise_exception=True)
@never_cache
@require_http_methods(["GET", "POST"])
def email_compose_multiple(request):
    result = request.session.get("multiple_email_result") if request.GET.get("result") == "1" else None
    initial = {}
    if result:
        initial = {"contacts": result["retry_ids"], "subject": result["subject"], "body": result["body"]}
    else:
        contact_id = request.GET.get("contact", "")
        if contact_id.isdigit():
            initial["contacts"] = [contact_id]
        template_id = request.GET.get("template", "")
        if template_id.isdigit():
            template = get_object_or_404(EmailTemplate, pk=template_id)
            initial.update(subject=template.subject, body=template.body)

    form = MultiContactComposeForm(request.POST if request.method == "POST" else None, initial=initial)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        prepared = []
        for contact in data["contacts"]:
            subject = personalize_email(data["subject"], contact)
            body = personalize_email(data["body"], contact)
            if not subject.strip() or len(subject) > 250 or "\r" in subject or "\n" in subject:
                form.add_error("subject", f"The personalized subject for {contact} must not be empty, exceed 250 characters, or contain line breaks.")
                break
            if not body.strip():
                form.add_error("body", f"The personalized message for {contact} must not be empty.")
                break
            prepared.append((contact, subject, body))
        if not form.errors:
            result = {"sent": [], "failed": [], "uncertain": [], "retry_ids": [],
                      "subject": data["subject"], "body": data["body"]}
            for contact, subject, body in prepared:
                recipient = contact.email
                try:
                    mailbox.send(request.user, recipient, subject, body)
                except mailbox.MailError as exc:
                    entry = {"contact": str(contact), "email": recipient, "error": str(exc)}
                    if mailbox.definitely_not_sent(exc):
                        result["failed"].append(entry)
                        result["retry_ids"].append(contact.pk)
                    else:
                        result["uncertain"].append(entry)
                else:
                    EmailActivity.objects.create(user=request.user, contact=contact, subject=subject, body=body, recipient=recipient)
                    result["sent"].append({"contact": str(contact), "email": recipient})
            request.session["multiple_email_result"] = result
            return redirect(f'{reverse("email_compose_multiple")}?result=1')
    return render(request, "crm/compose_multiple.html", {
        "form": form, "templates": EmailTemplate.objects.all(), "result": result,
    })


@login_required
@never_cache
def outlook_connect(request):
    account = MailAccount.objects.filter(user=request.user).first()
    initial = mailbox.server_settings(account)
    if account:
        initial["email"] = account.email
    form = MailConnectForm(request.POST if request.method == "POST" else None, initial=initial)
    action = request.POST.get("action", "save")
    if request.method == "POST" and action not in ("save", "test"):
        return HttpResponseBadRequest("Invalid email configuration action.")
    if request.method == "POST" and form.is_valid():
        try:
            if action == "test":
                mailbox.test_connection(**form.cleaned_data)
            else:
                mailbox.connect(request.user, **form.cleaned_data)
        except mailbox.MailError as exc:
            messages.error(request, str(exc))
        else:
            if action == "test":
                messages.success(request, "IMAP and SMTP connection test successful. No settings were saved and no email was sent. Re-enter your password to save.")
            else:
                messages.success(request, "Mailbox configuration saved.")
                return redirect("email_config")
    return render(request, "crm/mail_connect.html", {"form": form, "account": account})


@login_required
@require_POST
def outlook_disconnect(request):
    MailAccount.objects.filter(user=request.user).delete()
    messages.success(request, "Mailbox disconnected from this CRM.")
    return redirect("outlook_inbox")


@login_required
@never_cache
def outlook_inbox(request):
    account = MailAccount.objects.filter(user=request.user).first()
    return render(request, "crm/inbox.html", {"account": account})


@login_required
@never_cache
@require_GET
def email_inbox_table(request):
    account = MailAccount.objects.filter(user=request.user).first()
    emails = []
    inbox_error = ""
    if account:
        try:
            emails = mailbox.inbox(request.user)
        except mailbox.MailError as exc:
            inbox_error = str(exc)
    return render(request, "crm/partials/inbox_table.html", {
        "account": account, "emails": emails, "inbox_error": inbox_error,
    })


@login_required
@never_cache
def outlook_message(request):
    message_id = request.GET.get("id", "")
    if not message_id:
        raise Http404
    try:
        email = mailbox.get_message(request.user, message_id)
    except mailbox.MailError as exc:
        messages.error(request, str(exc))
        return redirect("outlook_inbox")
    return render(request, "crm/message.html", {
        "email": email, "message_id": message_id,
        "contacts": Contact.objects.filter(archived=False),
        "linked": EmailActivity.objects.filter(user=request.user, remote_id=message_id).select_related("contact").first(),
    })


@login_required
@permission_required("crm.add_emailactivity", raise_exception=True)
@require_POST
def outlook_link_message(request):
    message_id = request.POST.get("message_id", "")
    contact_id = request.POST.get("contact", "")
    if not message_id or len(message_id) > 1024 or not contact_id.isdigit():
        messages.error(request, "Select a contact and message.")
        return redirect("outlook_inbox")
    contact = get_object_or_404(Contact, pk=contact_id, archived=False)
    try:
        email = mailbox.get_message(request.user, message_id)
    except mailbox.MailError as exc:
        messages.error(request, str(exc))
        return redirect("outlook_inbox")
    sender = email["sender_address"]
    received_at = email["received_at"]
    EmailActivity.objects.update_or_create(
        user=request.user, remote_id=message_id,
        defaults={"contact": contact, "subject": (email.get("subject") or "(No subject)")[:250],
                  "recipient": sender, "sent_at": received_at, "direction": EmailActivity.Direction.RECEIVED},
    )
    messages.success(request, "Message linked to contact.")
    return redirect("resource_detail", resource="contacts", pk=contact.pk)
