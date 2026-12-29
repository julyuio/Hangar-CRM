"""REST API for the CRM, built with Django Ninja.

Write operations are validated with the same ModelForms as the web interface, so
business rules and Django model permissions are identical in both places.
"""
from datetime import date, datetime, timedelta
from decimal import Decimal

from django.contrib.auth.decorators import login_required
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models import F, Q
from django.forms.models import model_to_dict
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from ninja import Field, File, Form, ModelSchema, NinjaAPI, PatchDict, Router, Schema, UploadedFile
from ninja.errors import HttpError, ValidationError
from ninja.pagination import LimitOffsetPagination, paginate
from ninja.security import HttpBearer, django_auth

from .forms import (
    AttachmentForm, CompanyForm, ContactForm, DealForm, DocumentForm, EmailTemplateForm, LineItemForm,
    FundingOpportunityForm, NoteForm, TaskForm,
)
from .models import (
    ApiToken, Attachment, Company, Contact, Deal, EmailTemplate, FundingOpportunity, LineItem, Note,
    SalesDocument, Stage, Task,
)
from .views import SEARCH_FIELDS


class ApiTokenAuth(HttpBearer):
    openapi_scheme = "bearer"

    def authenticate(self, request, token):
        if not token.startswith(ApiToken.PREFIX):
            return None
        api_token = ApiToken.objects.select_related("user").filter(key_hash=ApiToken.hash_key(token)).first()
        if api_token is None or not api_token.user.is_active:
            return None
        ApiToken.objects.filter(pk=api_token.pk).update(last_used_at=timezone.now())
        request.user = api_token.user
        return api_token.user


api = NinjaAPI(
    title="Hangar CRM API",
    version="1.0.0",
    description="Bearer tokens are issued with `manage.py create_api_token`. "
                "Browser sessions also work; unsafe methods then require a CSRF token.",
    auth=[ApiTokenAuth(), django_auth],
    urls_namespace="api",
    docs_decorator=login_required,
)


# Helpers ------------------------------------------------------------------

def require_perm(request, action, model):
    if not request.user.has_perm(f"crm.{action}_{model._meta.model_name}"):
        raise HttpError(403, "You do not have permission to perform this action.")


def form_errors(*forms):
    errors = []
    for form in forms:
        for field, messages in form.errors.get_json_data().items():
            loc = ["body"] if field == "__all__" else ["body", field]
            errors.extend({"loc": loc, "msg": m["message"], "type": m["code"] or "invalid"} for m in messages)
    return errors


def form_data(instance, form_class, changes):
    """Build form data from model defaults (create) or current values (update), plus the changes."""
    data = {}
    if instance is None:
        for field in form_class._meta.model._meta.concrete_fields:
            if field.name in form_class._meta.fields and field.has_default():
                data[field.name] = field.get_default()
    else:
        for name, value in model_to_dict(instance, fields=form_class._meta.fields).items():
            if hasattr(value, "code"):  # django-countries Country
                value = value.code
            elif isinstance(value, datetime):
                value = value.replace(microsecond=0)  # matches the form widgets, which drop microseconds
            data[name] = value
    data.update(changes)
    return {key: "" if value is None else value for key, value in data.items()}


def validated_form(form_class, changes, instance=None, **kwargs):
    form = form_class(data=form_data(instance, form_class, changes), instance=instance, **kwargs)
    if not form.is_valid():
        raise ValidationError(form_errors(form))
    return form


def search(records, resource, q):
    q = q.strip()
    if not q:
        return records
    condition = Q()
    for field in SEARCH_FIELDS[resource]:
        condition |= Q(**{f"{field}__icontains": q})
    return records.filter(condition)


def deleted(request, model, pk):
    require_perm(request, "delete", model)
    get_object_or_404(model, pk=pk).delete()
    return 204, None


# Schemas ------------------------------------------------------------------

class UserOut(Schema):
    id: int
    username: str
    first_name: str
    last_name: str


class MeOut(UserOut):
    is_staff: bool
    permissions: list[str]


class StageOut(ModelSchema):
    class Meta:
        model = Stage
        fields = ["id", "name", "position", "is_closed"]


class CompanyOut(ModelSchema):
    class Meta:
        model = Company
        fields = ["id", "name", "email", "phone", "website", "tags", "archived", "created_at"]


class CompanyIn(Schema):
    name: str
    email: str = ""
    phone: str = ""
    website: str = ""
    tags: str = ""
    archived: bool = False


class ContactOut(ModelSchema):
    location: str
    effective_temperature: str

    class Meta:
        model = Contact
        fields = [
            "id", "first_name", "last_name", "company", "job_title", "email", "phone", "original_source",
            "status", "temperature", "tags", "archived", "created_at",
        ]

    @staticmethod
    def resolve_location(obj):
        return obj.location.code or ""


class ContactIn(Schema):
    first_name: str
    last_name: str = ""
    company: int | None = None
    job_title: str = ""
    email: str = ""
    phone: str = ""
    location: str = Field("", description="ISO country code; inferred from the email domain when omitted.")
    original_source: str = ""
    status: str = Contact.Status.NEW.value
    temperature: str = ""
    tags: str = ""
    archived: bool = False


class DealOut(ModelSchema):
    status: str

    class Meta:
        model = Deal
        fields = [
            "id", "name", "company", "contact", "stage", "owner", "value", "currency", "expected_close",
            "expected_expiration", "archived", "created_at",
        ]


class DealIn(Schema):
    name: str
    stage: int
    currency: str
    value: Decimal = Decimal("0")
    owner: int | None = Field(None, description="Defaults to the authenticated user.")
    company: int | None = None
    contact: int | None = None
    expected_close: date | None = None
    expected_expiration: date | None = Field(None, description="Defaults to one month from today when omitted.")
    archived: bool = False


class TaskOut(ModelSchema):
    class Meta:
        model = Task
        fields = [
            "id", "title", "description", "owner", "contact", "company", "deal", "due_at", "remind_at",
            "reminded_at", "priority", "completed", "archived", "created_at",
        ]


class TaskIn(Schema):
    title: str
    description: str = ""
    owner: int | None = Field(None, description="Defaults to the authenticated user.")
    contact: int | None = None
    company: int | None = None
    deal: int | None = None
    due_at: datetime | None = None
    remind_at: datetime | None = None
    priority: str = Task.Priority.NORMAL.value
    completed: bool = False
    archived: bool = False


class FundingOpportunityOut(ModelSchema):
    class Meta:
        model = FundingOpportunity
        fields = [
            "id", "title", "description", "owner", "contact", "company", "deal", "start_date", "call_website", "due_at", "remind_at",
            "reminded_at", "priority", "type", "status", "completed", "archived", "created_at",
        ]


class FundingOpportunityIn(Schema):
    title: str
    description: str = ""
    owner: int | None = Field(None, description="Defaults to the authenticated user.")
    contact: int | None = None
    company: int | None = None
    deal: int | None = None
    start_date: date | None = None
    call_website: str = ""
    due_at: datetime | None = None
    remind_at: datetime | None = None
    priority: str = FundingOpportunity.Priority.NORMAL.value
    type: str = FundingOpportunity.Type.UNKNOWN.value
    status: str = FundingOpportunity.Status.OPEN.value
    completed: bool = False
    archived: bool = False


class NoteOut(ModelSchema):
    class Meta:
        model = Note
        fields = ["id", "body", "author", "contact", "company", "deal", "funding", "created_at"]


class NoteIn(Schema):
    body: str
    contact: int | None = None
    company: int | None = None
    deal: int | None = None
    funding: int | None = None


class EmailTemplateOut(ModelSchema):
    class Meta:
        model = EmailTemplate
        fields = ["id", "name", "subject", "body"]


class EmailTemplateIn(Schema):
    name: str
    subject: str
    body: str


class LineItemOut(ModelSchema):
    total: Decimal

    class Meta:
        model = LineItem
        fields = ["id", "description", "quantity", "unit_price"]


class LineItemIn(Schema):
    description: str
    quantity: Decimal
    unit_price: Decimal


class DocumentOut(ModelSchema):
    items: list[LineItemOut]
    subtotal: Decimal
    tax: Decimal
    total: Decimal

    class Meta:
        model = SalesDocument
        fields = [
            "id", "kind", "number", "company", "contact", "deal", "status", "issue_date", "due_date",
            "tax_rate", "notes", "created_at",
        ]


class DocumentIn(Schema):
    kind: str
    number: str
    items: list[LineItemIn] = Field(..., min_length=1, description="Replaces all line items when updated.")
    company: int | None = None
    contact: int | None = None
    deal: int | None = None
    status: str = SalesDocument.Status.DRAFT.value
    issue_date: date | None = Field(None, description="Defaults to today when omitted.")
    due_date: date | None = None
    tax_rate: Decimal = Decimal("0")
    notes: str = ""


class AttachmentOut(ModelSchema):
    filename: str
    download_url: str

    class Meta:
        model = Attachment
        fields = ["id", "title", "contact", "company", "deal", "document", "uploaded_by", "created_at"]

    @staticmethod
    def resolve_filename(obj):
        return obj.file.name.rsplit("/", 1)[-1]

    @staticmethod
    def resolve_download_url(obj):
        return reverse("api:download_attachment", args=[obj.pk])


# Account ------------------------------------------------------------------

@api.get("/me", response=MeOut, tags=["account"])
def me(request):
    user = request.user
    return {
        "id": user.pk, "username": user.get_username(), "first_name": user.first_name,
        "last_name": user.last_name, "is_staff": user.is_staff, "permissions": sorted(user.get_all_permissions()),
    }


@api.get("/users", response=list[UserOut], tags=["account"])
@paginate(LimitOffsetPagination)
def list_users(request):
    return get_user_model().objects.filter(is_active=True).order_by("username")


@api.get("/stages", response=list[StageOut], tags=["deals"])
def list_stages(request):
    return Stage.objects.all()


# Companies ----------------------------------------------------------------

companies = Router(tags=["companies"])


@companies.get("", response=list[CompanyOut])
@paginate(LimitOffsetPagination)
def list_companies(request, q: str = "", archived: bool = False):
    records = Company.objects.all() if archived else Company.objects.filter(archived=False)
    return search(records, "companies", q)


@companies.post("", response={201: CompanyOut})
def create_company(request, payload: CompanyIn):
    require_perm(request, "add", Company)
    return 201, validated_form(CompanyForm, payload.model_dump(exclude_unset=True)).save()


@companies.get("/{int:pk}", response=CompanyOut)
def get_company(request, pk: int):
    return get_object_or_404(Company, pk=pk)


@companies.patch("/{int:pk}", response=CompanyOut)
def update_company(request, pk: int, payload: PatchDict[CompanyIn]):
    require_perm(request, "change", Company)
    return validated_form(CompanyForm, payload, get_object_or_404(Company, pk=pk)).save()


@companies.delete("/{int:pk}", response={204: None})
def delete_company(request, pk: int):
    return deleted(request, Company, pk)


# Contacts -----------------------------------------------------------------

contacts = Router(tags=["contacts"])


@contacts.get("", response=list[ContactOut])
@paginate(LimitOffsetPagination)
def list_contacts(
    request, q: str = "", archived: bool = False, company: int | None = None,
    status: str | None = None, temperature: str | None = None,
):
    Contact.apply_temperature_aging()
    records = Contact.objects.all() if archived else Contact.objects.filter(archived=False)
    filters = {"company": company, "status": status, "temperature": temperature}
    records = records.filter(**{key: value for key, value in filters.items() if value is not None})
    return search(records, "contacts", q)


@contacts.post("", response={201: ContactOut})
def create_contact(request, payload: ContactIn):
    require_perm(request, "add", Contact)
    changes = payload.model_dump(exclude_unset=True)
    if "location" in changes:
        changes["location_manual"] = "1"
    form = validated_form(ContactForm, changes)
    with transaction.atomic():
        contact = form.save()
        # Mirrors the web interface: every new contact gets a follow-up task.
        Task.objects.create(
            title=f"Contact {contact}"[:200], owner=request.user, contact=contact,
            due_at=timezone.localtime(timezone.now()) + timedelta(days=1),
        )
    return 201, contact


@contacts.get("/{int:pk}", response=ContactOut)
def get_contact(request, pk: int):
    Contact.apply_temperature_aging()
    return get_object_or_404(Contact, pk=pk)


@contacts.patch("/{int:pk}", response=ContactOut)
def update_contact(request, pk: int, payload: PatchDict[ContactIn]):
    require_perm(request, "change", Contact)
    return validated_form(ContactForm, payload, get_object_or_404(Contact, pk=pk)).save()


@contacts.delete("/{int:pk}", response={204: None})
def delete_contact(request, pk: int):
    return deleted(request, Contact, pk)


# Deals --------------------------------------------------------------------

deals = Router(tags=["deals"])


@deals.get("", response=list[DealOut])
@paginate(LimitOffsetPagination)
def list_deals(
    request, q: str = "", archived: bool = False, stage: int | None = None, owner: int | None = None,
    company: int | None = None, contact: int | None = None,
    expected_close_from: date | None = None, expected_close_to: date | None = None,
):
    records = Deal.objects.select_related("stage")
    if not archived:
        records = records.filter(archived=False)
    filters = {
        "stage": stage, "owner": owner, "company": company, "contact": contact,
        "expected_close__gte": expected_close_from, "expected_close__lte": expected_close_to,
    }
    records = records.filter(**{key: value for key, value in filters.items() if value is not None})
    return search(records, "deals", q)


@deals.post("", response={201: DealOut})
def create_deal(request, payload: DealIn):
    require_perm(request, "add", Deal)
    changes = payload.model_dump(exclude_unset=True)
    changes.setdefault("owner", request.user.pk)
    return 201, validated_form(DealForm, changes).save()


@deals.get("/{int:pk}", response=DealOut)
def get_deal(request, pk: int):
    return get_object_or_404(Deal.objects.select_related("stage"), pk=pk)


@deals.patch("/{int:pk}", response=DealOut)
def update_deal(request, pk: int, payload: PatchDict[DealIn]):
    require_perm(request, "change", Deal)
    return validated_form(DealForm, payload, get_object_or_404(Deal, pk=pk)).save()


@deals.delete("/{int:pk}", response={204: None})
def delete_deal(request, pk: int):
    return deleted(request, Deal, pk)


# Tasks --------------------------------------------------------------------

tasks = Router(tags=["tasks"])


@tasks.get("", response=list[TaskOut])
@paginate(LimitOffsetPagination)
def list_tasks(
    request, q: str = "", archived: bool = False, completed: bool | None = None, owner: int | None = None,
    contact: int | None = None, company: int | None = None, deal: int | None = None,
    due_from: date | None = None, due_to: date | None = None,
):
    records = Task.objects.all() if archived else Task.objects.filter(archived=False)
    filters = {
        "completed": completed, "owner": owner, "contact": contact, "company": company, "deal": deal,
        "due_at__date__gte": due_from, "due_at__date__lte": due_to,
    }
    records = records.filter(**{key: value for key, value in filters.items() if value is not None})
    return search(records, "tasks", q).order_by("completed", F("due_at").asc(nulls_last=True), "-created_at")


@tasks.post("", response={201: TaskOut})
def create_task(request, payload: TaskIn):
    require_perm(request, "add", Task)
    changes = payload.model_dump(exclude_unset=True)
    changes.setdefault("owner", request.user.pk)
    return 201, validated_form(TaskForm, changes).save()


@tasks.get("/{int:pk}", response=TaskOut)
def get_task(request, pk: int):
    return get_object_or_404(Task, pk=pk)


@tasks.patch("/{int:pk}", response=TaskOut)
def update_task(request, pk: int, payload: PatchDict[TaskIn]):
    require_perm(request, "change", Task)
    return validated_form(TaskForm, payload, get_object_or_404(Task, pk=pk)).save()


@tasks.delete("/{int:pk}", response={204: None})
def delete_task(request, pk: int):
    return deleted(request, Task, pk)


# Funding opportunities -----------------------------------------------------

funding = Router(tags=["funding opportunities"])


@funding.get("", response=list[FundingOpportunityOut])
@paginate(LimitOffsetPagination)
def list_funding_opportunities(
    request, q: str = "", archived: bool = False, completed: bool | None = None, owner: int | None = None,
    contact: int | None = None, company: int | None = None, deal: int | None = None,
    due_from: date | None = None, due_to: date | None = None, status: str | None = None,
):
    records = FundingOpportunity.objects.all() if archived else FundingOpportunity.objects.filter(archived=False)
    filters = {
        "completed": completed, "owner": owner, "contact": contact, "company": company, "deal": deal, "status": status,
        "due_at__date__gte": due_from, "due_at__date__lte": due_to,
    }
    records = records.filter(**{key: value for key, value in filters.items() if value is not None})
    return search(records, "funding", q).order_by("completed", F("due_at").asc(nulls_last=True), "-created_at")


def funding_changes(changes, instance=None):
    changes = dict(changes)
    if "completed" in changes:
        completed = changes.pop("completed")
        status = changes.get("status")
        if status is not None:
            if status in FundingOpportunity.Status.values and (status in FundingOpportunity.COMPLETED_STATUSES) != completed:
                raise ValidationError([{"loc": ["body", "completed"], "msg": "Completed must match the funding status.", "type": "value_error"}])
        elif instance is None or instance.completed != completed:
            changes["status"] = FundingOpportunity.Status.CLOSED if completed else FundingOpportunity.Status.OPEN
    return changes


@funding.post("", response={201: FundingOpportunityOut})
def create_funding_opportunity(request, payload: FundingOpportunityIn):
    require_perm(request, "add", FundingOpportunity)
    changes = funding_changes(payload.model_dump(exclude_unset=True))
    changes.setdefault("owner", request.user.pk)
    return 201, validated_form(FundingOpportunityForm, changes).save()


@funding.get("/{int:pk}", response=FundingOpportunityOut)
def get_funding_opportunity(request, pk: int):
    return get_object_or_404(FundingOpportunity, pk=pk)


@funding.patch("/{int:pk}", response=FundingOpportunityOut)
def update_funding_opportunity(request, pk: int, payload: PatchDict[FundingOpportunityIn]):
    require_perm(request, "change", FundingOpportunity)
    instance = get_object_or_404(FundingOpportunity, pk=pk)
    return validated_form(FundingOpportunityForm, funding_changes(payload, instance), instance).save()


@funding.delete("/{int:pk}", response={204: None})
def delete_funding_opportunity(request, pk: int):
    return deleted(request, FundingOpportunity, pk)


# Notes --------------------------------------------------------------------

notes = Router(tags=["notes"])


@notes.get("", response=list[NoteOut])
@paginate(LimitOffsetPagination)
def list_notes(request, contact: int | None = None, company: int | None = None, deal: int | None = None,
               funding: int | None = None):
    filters = {"contact": contact, "company": company, "deal": deal, "funding": funding}
    return Note.objects.filter(**{key: value for key, value in filters.items() if value is not None})


@notes.post("", response={201: NoteOut})
def create_note(request, payload: NoteIn):
    require_perm(request, "add", Note)
    targets = {
        relation: get_object_or_404(model, pk=getattr(payload, relation))
        for relation, model in (("contact", Contact), ("company", Company), ("deal", Deal),
                                ("funding", FundingOpportunity))
        if getattr(payload, relation) is not None
    }
    if len(targets) != 1:
        raise ValidationError([{"loc": ["body"], "msg": "Set exactly one of contact, company, deal or funding.", "type": "invalid"}])
    note = validated_form(NoteForm, {"body": payload.body}).save(commit=False)
    note.author = request.user
    for relation, record in targets.items():
        setattr(note, relation, record)
    note.save()
    return 201, note


@notes.get("/{int:pk}", response=NoteOut)
def get_note(request, pk: int):
    return get_object_or_404(Note, pk=pk)


# Email templates ----------------------------------------------------------

templates = Router(tags=["email templates"])


@templates.get("", response=list[EmailTemplateOut])
@paginate(LimitOffsetPagination)
def list_templates(request, q: str = ""):
    return search(EmailTemplate.objects.all(), "templates", q)


@templates.post("", response={201: EmailTemplateOut})
def create_template(request, payload: EmailTemplateIn):
    require_perm(request, "add", EmailTemplate)
    return 201, validated_form(EmailTemplateForm, payload.model_dump()).save()


@templates.get("/{int:pk}", response=EmailTemplateOut)
def get_template(request, pk: int):
    return get_object_or_404(EmailTemplate, pk=pk)


@templates.patch("/{int:pk}", response=EmailTemplateOut)
def update_template(request, pk: int, payload: PatchDict[EmailTemplateIn]):
    require_perm(request, "change", EmailTemplate)
    return validated_form(EmailTemplateForm, payload, get_object_or_404(EmailTemplate, pk=pk)).save()


@templates.delete("/{int:pk}", response={204: None})
def delete_template(request, pk: int):
    return deleted(request, EmailTemplate, pk)


# Sales documents ----------------------------------------------------------

documents = Router(tags=["documents"])
DOCUMENTS = SalesDocument.objects.prefetch_related("items")


def save_document(changes, document=None):
    items = changes.pop("items", None)
    form = DocumentForm(data=form_data(document, DocumentForm, changes), instance=document)
    item_forms = [LineItemForm(data=form_data(None, LineItemForm, item)) for item in items or []]
    valid = all([form.is_valid(), *(item_form.is_valid() for item_form in item_forms)])
    errors = [] if valid else form_errors(form, *item_forms)
    if items is not None and not items:
        errors.append({"loc": ["body", "items"], "msg": "Add at least one line item.", "type": "min_length"})
    if errors:
        raise ValidationError(errors)
    try:
        with transaction.atomic():
            document = form.save()
            if items is not None:
                document.items.all().delete()
                for item_form in item_forms:
                    item = item_form.save(commit=False)
                    item.document = document
                    item.save()
    except IntegrityError as exc:
        if SalesDocument.objects.filter(number=form.cleaned_data["number"]).exclude(pk=document.pk).exists():
            raise HttpError(409, "This number is already in use.") from exc
        raise
    return DOCUMENTS.get(pk=document.pk)


@documents.get("", response=list[DocumentOut])
@paginate(LimitOffsetPagination)
def list_documents(
    request, q: str = "", kind: str | None = None, status: str | None = None,
    company: int | None = None, contact: int | None = None, deal: int | None = None,
):
    filters = {"kind": kind, "status": status, "company": company, "contact": contact, "deal": deal}
    records = DOCUMENTS.filter(**{key: value for key, value in filters.items() if value is not None})
    q = q.strip()
    return records.filter(Q(number__icontains=q) | Q(company__name__icontains=q)) if q else records


@documents.post("", response={201: DocumentOut})
def create_document(request, payload: DocumentIn):
    require_perm(request, "add", SalesDocument)
    return 201, save_document(payload.model_dump(exclude_unset=True))


@documents.get("/{int:pk}", response=DocumentOut)
def get_document(request, pk: int):
    return get_object_or_404(DOCUMENTS, pk=pk)


@documents.patch("/{int:pk}", response=DocumentOut)
def update_document(request, pk: int, payload: PatchDict[DocumentIn]):
    require_perm(request, "change", SalesDocument)
    return save_document(payload, get_object_or_404(SalesDocument, pk=pk))


@documents.delete("/{int:pk}", response={204: None})
def delete_document(request, pk: int):
    return deleted(request, SalesDocument, pk)


# Attachments --------------------------------------------------------------

attachments = Router(tags=["attachments"])


@attachments.get("", response=list[AttachmentOut])
@paginate(LimitOffsetPagination)
def list_attachments(
    request, contact: int | None = None, company: int | None = None, deal: int | None = None,
    document: int | None = None,
):
    filters = {"contact": contact, "company": company, "deal": deal, "document": document}
    return Attachment.objects.filter(**{key: value for key, value in filters.items() if value is not None}).order_by("-created_at")


@attachments.post("", response={201: AttachmentOut})
def upload_attachment(
    request, file: File[UploadedFile], title: Form[str], contact: Form[int | None] = None,
    company: Form[int | None] = None, deal: Form[int | None] = None, document: Form[int | None] = None,
):
    require_perm(request, "add", Attachment)
    data = {"title": title, "contact": contact, "company": company, "deal": deal, "document": document}
    form = AttachmentForm(data={k: "" if v is None else v for k, v in data.items()}, files={"file": file})
    if not form.is_valid():
        raise ValidationError(form_errors(form))
    attachment = form.save(commit=False)
    attachment.uploaded_by = request.user
    attachment.save()
    return 201, attachment


@attachments.get("/{int:pk}", response=AttachmentOut)
def get_attachment(request, pk: int):
    return get_object_or_404(Attachment, pk=pk)


@attachments.get("/{int:pk}/download", url_name="download_attachment")
def download_attachment(request, pk: int):
    attachment = get_object_or_404(Attachment, pk=pk)
    try:
        return FileResponse(
            attachment.file.open("rb"), as_attachment=True, filename=attachment.file.name.rsplit("/", 1)[-1],
        )
    except FileNotFoundError as exc:
        raise Http404("File not found.") from exc


api.add_router("/companies", companies)
api.add_router("/contacts", contacts)
api.add_router("/deals", deals)
api.add_router("/tasks", tasks)
api.add_router("/funding", funding)
api.add_router("/notes", notes)
api.add_router("/templates", templates)
api.add_router("/documents", documents)
api.add_router("/attachments", attachments)
