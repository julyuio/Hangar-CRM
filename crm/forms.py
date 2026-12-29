import re

from django import forms
from django.contrib.auth import get_user_model
from django.core.validators import DomainNameValidator
from django.core.validators import validate_email
from django.core.exceptions import ValidationError
from django.forms import inlineformset_factory
from django_countries import countries

from .models import (
    Attachment, Company, Contact, Deal, EmailTemplate, FundingOpportunity, LineItem, Note,
    SalesDocument, Task,
)


class StyledModelForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            if isinstance(field.widget, forms.CheckboxInput):
                field.widget.attrs["class"] = "checkbox checkbox-sm"
            elif isinstance(field.widget, forms.Select):
                field.widget.attrs["class"] = "select select-bordered w-full"
            elif isinstance(field.widget, forms.Textarea):
                field.widget.attrs.update({"class": "textarea textarea-bordered w-full", "rows": 4})
            else:
                field.widget.attrs["class"] = "input input-bordered w-full"


class CompanyForm(StyledModelForm):
    class Meta:
        model = Company
        fields = ["name", "email", "phone", "website", "tags", "archived"]


class CompanyChoiceField(forms.ModelChoiceField):
    def to_python(self, value):
        if value == "__new__":
            return None
        return super().to_python(value)


def country_from_email(email):
    domain = email.rpartition("@")[2].lower().rstrip(".")
    suffix = domain.rpartition(".")[2]
    code = "GB" if suffix == "uk" else suffix.upper()
    return code if len(suffix) == 2 and code in countries else ""


class ContactStatusSelect(forms.Select):
    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex=subindex, attrs=attrs)
        option_value = str(value)
        description = Contact.STATUS_DESCRIPTIONS.get(option_value)
        if description:
            option["attrs"]["title"] = description
        return option


class ContactForm(StyledModelForm):
    company = CompanyChoiceField(queryset=Company.objects.all(), required=False)
    new_company = forms.CharField(max_length=200, required=False, label="New company name")
    status = forms.ChoiceField(
        choices=Contact.Status.choices,
        required=False,
        initial=Contact.Status.NEW,
        widget=ContactStatusSelect,
    )

    class Meta:
        model = Contact
        fields = ["first_name", "last_name", "company", "new_company", "job_title", "email", "phone", "location", "original_source", "status", "temperature", "tags", "archived"]
        widgets = {"status": ContactStatusSelect}
        help_texts = {"location": "Suggested from the email domain when possible; please verify."}

    def __init__(self, *args, can_add_company=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.can_add_company = can_add_company
        if can_add_company:
            self.fields["company"].choices = [
                *self.fields["company"].choices, ("__new__", "+ Add a new company")
            ]
            self.fields["new_company"].widget.attrs["data-new-company-name"] = "true"
        else:
            self.fields.pop("new_company")

    def clean(self):
        data = super().clean()
        if not data.get("status"):
            data["status"] = Contact.Status.NEW
        if data["status"] == Contact.Status.NEW and not data.get("temperature"):
            data["temperature"] = Contact.Temperature.COLD
        if self.data.get("company") == "__new__":
            if not self.can_add_company:
                self.add_error("company", "You do not have permission to add a company.")
            elif not data.get("new_company"):
                self.add_error("new_company", "Enter a company name.")
            elif Company.objects.filter(name__iexact=data["new_company"]).exists():
                self.add_error("new_company", "A company with this name already exists; select it instead.")
        if (not self.instance.pk and not data.get("location") and data.get("email")
                and self.data.get("location_manual") != "1"):
            data["location"] = country_from_email(data["email"])
        return data


class ContactInlineForm(StyledModelForm):
    class Meta:
        model = Contact
        fields = ["company", "job_title", "email", "phone", "location", "original_source", "status", "temperature", "tags"]
        widgets = {"status": ContactStatusSelect}

    def __init__(self, field_name, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields = {field_name: self.fields[field_name]}


class GroupedDecimalField(forms.DecimalField):
    def to_python(self, value):
        if isinstance(value, str) and "," in value:
            if not re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?", value.strip()):
                raise forms.ValidationError("Enter a valid amount, using commas as thousands separators.")
            value = value.replace(",", "")
        return super().to_python(value)


class DealForm(StyledModelForm):
    value = GroupedDecimalField(
        max_digits=12, decimal_places=2, min_value=0,
        widget=forms.TextInput(attrs={"inputmode": "decimal", "data-grouped-amount": "true"}),
    )

    class Meta:
        model = Deal
        fields = ["name", "company", "contact", "stage", "owner", "value", "currency", "expected_close", "expected_expiration", "archived"]
        widgets = {
            "expected_close": forms.DateInput(attrs={"type": "date"}),
            "expected_expiration": forms.DateInput(attrs={"type": "date"}),
        }
        help_texts = {"expected_expiration": "The deal remains active through this date."}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["currency"].required = True

class TaskForm(StyledModelForm):
    class Meta:
        model = Task
        fields = ["title", "description", "owner", "contact", "company", "deal", "due_at", "remind_at", "priority", "completed", "archived"]
        widgets = {
            "due_at": forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
            "remind_at": forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
        }

    def save(self, commit=True):
        task = super().save(commit=False)
        if "remind_at" in self.changed_data:
            task.reminded_at = None
        if commit:
            task.save()
        return task


class FundingOpportunityForm(StyledModelForm):
    class Meta:
        model = FundingOpportunity
        fields = ["title", "description", "owner", "contact", "company", "deal", "start_date", "call_website", "due_at", "remind_at", "priority", "type", "status", "archived"]
        widgets = {
            "start_date": forms.DateInput(attrs={"type": "date"}),
            "due_at": forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
            "remind_at": forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
        }

    def save(self, commit=True):
        opportunity = super().save(commit=False)
        if "remind_at" in self.changed_data:
            opportunity.reminded_at = None
        if commit:
            opportunity.save()
        return opportunity


class FundingStatusForm(StyledModelForm):
    class Meta:
        model = FundingOpportunity
        fields = ["status"]


class FundingInlineForm(FundingOpportunityForm):
    class Meta(FundingOpportunityForm.Meta):
        fields = ["contact", "owner", "deal", "start_date", "call_website", "due_at", "remind_at", "priority", "type", "status", "description"]

    def __init__(self, field_name, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields = {field_name: self.fields[field_name]}


# Convenience alias matching the Funding section name.
FundingForm = FundingOpportunityForm


class NoteForm(StyledModelForm):
    class Meta:
        model = Note
        fields = ["body"]
        labels = {"body": "Add a note"}


class EmailTemplateForm(StyledModelForm):
    class Meta:
        model = EmailTemplate
        fields = ["name", "subject", "body"]


class DocumentForm(StyledModelForm):
    class Meta:
        model = SalesDocument
        fields = ["kind", "number", "company", "contact", "deal", "status", "issue_date", "due_date", "tax_rate", "notes"]
        widgets = {
            "issue_date": forms.DateInput(attrs={"type": "date"}),
            "due_date": forms.DateInput(attrs={"type": "date"}),
        }


class LineItemForm(StyledModelForm):
    class Meta:
        model = LineItem
        fields = ["description", "quantity", "unit_price"]


LineItemFormSet = inlineformset_factory(
    SalesDocument, LineItem, form=LineItemForm, extra=3, can_delete=True, min_num=1, validate_min=True
)


class AttachmentForm(StyledModelForm):
    class Meta:
        model = Attachment
        fields = ["title", "file", "contact", "company", "deal", "document"]

    def clean_file(self):
        file = self.cleaned_data["file"]
        if file.size > 10 * 1024 * 1024:
            raise forms.ValidationError("Files must be 10 MB or smaller.")
        return file


class MailConnectForm(forms.Form):
    email = forms.EmailField(label="Mailbox address")
    password = forms.CharField(label="Mailbox password", strip=False, widget=forms.PasswordInput(
        attrs={"autocomplete": "current-password"},
    ))
    imap_host = forms.CharField(label="IMAP server", max_length=253, validators=[DomainNameValidator()])
    imap_port = forms.IntegerField(label="IMAP port", min_value=1, max_value=65535)
    smtp_host = forms.CharField(label="SMTP server", max_length=253, validators=[DomainNameValidator()])
    smtp_port = forms.IntegerField(label="SMTP port", min_value=1, max_value=65535)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs["class"] = "input input-bordered w-full"

    def clean_password(self):
        password = self.cleaned_data["password"]
        if "\r" in password or "\n" in password:
            raise forms.ValidationError("The password cannot contain a line break.")
        return password


class ComposeForm(forms.Form):
    contact = forms.ModelChoiceField(queryset=Contact.objects.filter(archived=False), required=False)
    recipient = forms.EmailField()
    subject = forms.CharField(max_length=250)
    body = forms.CharField(widget=forms.Textarea(attrs={"rows": 12}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            kind = "select" if isinstance(field.widget, forms.Select) else (
                "textarea" if isinstance(field.widget, forms.Textarea) else "input"
            )
            field.widget.attrs["class"] = f"{kind} {kind}-bordered w-full"


class EmailContactMultipleChoiceField(forms.ModelMultipleChoiceField):
    def label_from_instance(self, contact):
        return " — ".join((
            str(contact), contact.email or "No email address", str(contact.company) if contact.company else "No company",
            contact.tags or "No tags", contact.effective_temperature_display or "No temperature",
        ))


class MultiContactComposeForm(forms.Form):
    contacts = EmailContactMultipleChoiceField(
        queryset=Contact.objects.filter(archived=False).select_related("company"),
        widget=forms.CheckboxSelectMultiple,
        label="Contacts",
    )
    subject = forms.CharField(max_length=250, widget=forms.TextInput(attrs={"class": "input input-bordered w-full"}))
    body = forms.CharField(widget=forms.Textarea(attrs={"class": "textarea textarea-bordered w-full", "rows": 12}))

    def clean_contacts(self):
        contacts = self.cleaned_data["contacts"]
        addresses = set()
        for contact in contacts:
            try:
                validate_email(contact.email)
            except ValidationError:
                raise forms.ValidationError(f"{contact} does not have a valid email address.")
            address = contact.email.casefold()
            if address in addresses:
                raise forms.ValidationError(f"Multiple selected contacts use {contact.email}. Select only one.")
            addresses.add(address)
        return contacts

    def clean_subject(self):
        subject = self.cleaned_data["subject"]
        if "\r" in subject or "\n" in subject:
            raise forms.ValidationError("The subject cannot contain a line break.")
        return subject


class OwnerDateFilter(forms.Form):
    owner = forms.ModelChoiceField(queryset=get_user_model().objects.order_by("username"), required=False)
    date_from = forms.DateField(required=False)
    date_to = forms.DateField(required=False)

    def clean(self):
        data = super().clean()
        if data.get("date_from") and data.get("date_to") and data["date_from"] > data["date_to"]:
            raise forms.ValidationError("The start date must be before the end date.")
        return data
