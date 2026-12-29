from calendar import monthrange
from datetime import timedelta
from decimal import Decimal
import hashlib
import secrets

from django.conf import settings
from django.core.validators import FileExtensionValidator, MinValueValidator
from django.db import models
from django.utils import timezone
from django_countries.fields import CountryField
import pycountry


def currency_choices():
    return sorted((currency.alpha_3, f"{currency.alpha_3} — {currency.name}") for currency in pycountry.currencies)


def rate_currency_choices():
    return [choice for choice in currency_choices() if choice[0] != "EUR"]


def default_deal_expiration():
    today = timezone.localdate()
    year = today.year + (today.month == 12)
    month = today.month % 12 + 1
    return today.replace(year=year, month=month, day=min(today.day, monthrange(year, month)[1]))


class Company(models.Model):
    name = models.CharField(max_length=200)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=50, blank=True)
    website = models.URLField(blank=True)
    tags = models.CharField(max_length=250, blank=True, help_text="Comma-separated tags")
    archived = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "companies"

    def __str__(self):
        return self.name


class Contact(models.Model):
    class OriginalSource(models.TextChoices):
        ORGANIC_SEARCH = "organic_search", "Organic search"
        PAID_SEARCH = "paid_search", "Paid search"
        REFERRAL = "referral", "Referral"
        EVENT = "event", "Event"
        WEBSITE = "website", "Website"
        PARTNER = "partner", "Partner"
        DIRECT = "direct", "Direct"
        INSTAGRAM = "instagram", "Instagram"

    class Status(models.TextChoices):
        NEW = "new", "New"
        WORKING = "working", "Working"
        QUALIFIED = "qualified", "Qualified"
        DISQUALIFIED = "disqualified", "Disqualified"
        NURTURE = "nurture", "Nurture"
        OPPORTUNITY = "opportunity", "Opportunity"

    class Temperature(models.TextChoices):
        FROZEN = "frozen", "🧊🧊 Frozen"
        COLD = "cold", "❄️ Cold"
        WARM = "warm", "🌡️ Warm"
        HOT = "hot", "🔥 Hot"

    STATUS_DESCRIPTIONS = {
        Status.NEW: "Lead has entered the CRM",
        Status.WORKING: "A seller or workflow is actively evaluating the lead",
        Status.QUALIFIED: "Fit and business relevance have been confirmed",
        Status.DISQUALIFIED: "The lead does not meet agreed criteria",
        Status.NURTURE: "The lead may become relevant later",
        Status.OPPORTUNITY: "A defined sales process or buying motion has started",
    }

    first_name = models.CharField(max_length=100)
    last_name = models.CharField(max_length=100, blank=True)
    company = models.ForeignKey(Company, null=True, blank=True, on_delete=models.SET_NULL)
    job_title = models.CharField(max_length=150, blank=True)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=50, blank=True)
    location = CountryField(blank=True)
    original_source = models.CharField(max_length=20, choices=OriginalSource, blank=True)
    status = models.CharField(max_length=20, choices=Status, default=Status.NEW)
    temperature = models.CharField(max_length=10, choices=Temperature, blank=True)
    tags = models.CharField(max_length=250, blank=True, help_text="Comma-separated tags")
    archived = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["first_name", "last_name"]

    def __str__(self):
        return f"{self.first_name} {self.last_name}".strip()

    def save(self, *args, **kwargs):
        if self.status == self.Status.NEW and not self.temperature:
            self.temperature = self.Temperature.COLD
        super().save(*args, **kwargs)

    @property
    def status_description(self):
        return self.STATUS_DESCRIPTIONS.get(self.status, "")

    @property
    def effective_temperature(self):
        if (
            self.status == self.Status.NEW
            and self.temperature == self.Temperature.COLD
            and self.created_at
            and timezone.now() - self.created_at >= timedelta(days=30)
        ):
            return self.Temperature.FROZEN
        return self.temperature

    @property
    def effective_temperature_display(self):
        if not self.effective_temperature:
            return ""
        return dict(self.Temperature.choices).get(self.effective_temperature, "")

    @classmethod
    def apply_temperature_aging(cls):
        cutoff = timezone.now() - timedelta(days=30)
        cls.objects.filter(
            status=cls.Status.NEW,
            temperature=cls.Temperature.COLD,
            created_at__lte=cutoff,
        ).update(temperature=cls.Temperature.FROZEN)


class Stage(models.Model):
    name = models.CharField(max_length=80, unique=True)
    position = models.PositiveIntegerField(default=0)
    is_closed = models.BooleanField(default=False)

    class Meta:
        ordering = ["position", "name"]

    def __str__(self):
        return self.name


class Deal(models.Model):
    name = models.CharField(max_length=200)
    company = models.ForeignKey(Company, null=True, blank=True, on_delete=models.SET_NULL)
    contact = models.ForeignKey(Contact, null=True, blank=True, on_delete=models.SET_NULL)
    stage = models.ForeignKey(Stage, on_delete=models.PROTECT)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    value = models.DecimalField(max_digits=12, decimal_places=2, default=0, validators=[MinValueValidator(0)])
    currency = models.CharField(max_length=3, choices=currency_choices, blank=True)
    expected_close = models.DateField(null=True, blank=True)
    expected_expiration = models.DateField(null=True, blank=True, default=default_deal_expiration)
    archived = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.name

    @property
    def status(self):
        if self.stage.is_closed:
            return "Closed"
        if self.expected_expiration is None:
            return "No expiry date"
        return "Expired" if self.expected_expiration < timezone.localdate() else "Active"


class ExchangeRate(models.Model):
    currency = models.CharField(max_length=3, choices=rate_currency_choices, unique=True)
    eur_per_unit = models.DecimalField(
        "EUR per unit", max_digits=22, decimal_places=12,
        validators=[MinValueValidator(Decimal("0.000000000001"))],
        help_text="Value of one unit of this currency in EUR. Update this rate manually.",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["currency"]
        constraints = [
            models.CheckConstraint(condition=models.Q(eur_per_unit__gt=0), name="exchange_rate_positive"),
            models.CheckConstraint(condition=~models.Q(currency="EUR"), name="exchange_rate_not_eur"),
        ]

    def __str__(self):
        return f"{self.currency}: {self.eur_per_unit} EUR"


class DashboardSnapshot(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    date = models.DateField()
    contact_count = models.PositiveIntegerField()
    deal_count = models.PositiveIntegerField()
    task_count = models.PositiveIntegerField()
    pipeline_total = models.CharField(max_length=64, null=True)
    reporting_currency = models.CharField(max_length=3)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "date"], name="unique_dashboard_snapshot_user_date"),
        ]


class Task(models.Model):
    class Priority(models.TextChoices):
        LOW = "low", "Low"
        NORMAL = "normal", "Normal"
        HIGH = "high", "High"

    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    contact = models.ForeignKey(Contact, null=True, blank=True, on_delete=models.SET_NULL)
    company = models.ForeignKey(Company, null=True, blank=True, on_delete=models.SET_NULL)
    deal = models.ForeignKey(Deal, null=True, blank=True, on_delete=models.SET_NULL)
    due_at = models.DateTimeField(null=True, blank=True)
    remind_at = models.DateTimeField(null=True, blank=True)
    reminded_at = models.DateTimeField(null=True, blank=True, editable=False)
    priority = models.CharField(max_length=10, choices=Priority, default=Priority.NORMAL)
    completed = models.BooleanField(default=False)
    archived = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["completed", "due_at", "-created_at"]

    def __str__(self):
        return self.title


class FundingOpportunity(models.Model):
    class Priority(models.TextChoices):
        LOW = "low", "Low"
        NORMAL = "normal", "Normal"
        HIGH = "high", "High"

    class Type(models.TextChoices):
        GRANT = "grant", "Grant"
        VC = "vc", "VC"
        UNKNOWN = "unknown", "Unknown"

    class Status(models.TextChoices):
        EXPLORING = "exploring", "Exploring"
        FUTURE = "future", "Future"
        OPEN = "open", "Open"
        PROPOSAL = "proposal", "Proposal"
        SUBMITTED = "submitted", "Submitted"
        WON = "won", "Won"
        CLOSED = "closed", "Closed"
        LOST = "lost", "Lost"

    COMPLETED_STATUSES = (Status.WON, Status.CLOSED, Status.LOST)

    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    contact = models.ForeignKey(Contact, null=True, blank=True, on_delete=models.SET_NULL)
    company = models.ForeignKey(Company, null=True, blank=True, on_delete=models.SET_NULL)
    deal = models.ForeignKey(Deal, null=True, blank=True, on_delete=models.SET_NULL)
    start_date = models.DateField(null=True, blank=True)
    call_website = models.URLField(blank=True)
    due_at = models.DateTimeField(null=True, blank=True)
    remind_at = models.DateTimeField(null=True, blank=True)
    reminded_at = models.DateTimeField(null=True, blank=True, editable=False)
    priority = models.CharField(max_length=10, choices=Priority, default=Priority.NORMAL)
    type = models.CharField(max_length=10, choices=Type, default=Type.UNKNOWN)
    status = models.CharField(max_length=10, choices=Status, default=Status.OPEN)
    completed = models.BooleanField(default=False)
    archived = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["completed", "due_at", "-created_at"]

    def __str__(self):
        return self.title

    def save(self, *args, **kwargs):
        self.completed = self.status in self.COMPLETED_STATUSES
        if kwargs.get("update_fields") is not None and "status" in kwargs["update_fields"]:
            kwargs["update_fields"] = set(kwargs["update_fields"]) | {"completed"}
        super().save(*args, **kwargs)


# Convenience alias for code that refers to the section as Funding.
Funding = FundingOpportunity


class Note(models.Model):
    body = models.TextField()
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    contact = models.ForeignKey(Contact, null=True, blank=True, on_delete=models.CASCADE)
    company = models.ForeignKey(Company, null=True, blank=True, on_delete=models.CASCADE)
    deal = models.ForeignKey(Deal, null=True, blank=True, on_delete=models.CASCADE)
    funding = models.ForeignKey(FundingOpportunity, null=True, blank=True, on_delete=models.CASCADE)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class ContactImportRow(models.Model):
    workbook_hash = models.CharField(max_length=64)
    sheet = models.CharField(max_length=100)
    row_number = models.PositiveIntegerField()
    contact = models.ForeignKey(Contact, null=True, on_delete=models.SET_NULL)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["workbook_hash", "sheet", "row_number"], name="unique_contact_import_row"
            ),
        ]


class EmailTemplate(models.Model):
    name = models.CharField(max_length=150)
    subject = models.CharField(max_length=250)
    body = models.TextField(help_text="Placeholders: {first_name}, {last_name}, {company}")

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class OutlookAccount(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    encrypted_cache = models.BinaryField()
    account_id = models.CharField(max_length=255)
    email = models.EmailField(blank=True)


class MailAccount(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    email = models.EmailField()
    encrypted_password = models.BinaryField()
    imap_host = models.CharField(max_length=253, blank=True)
    imap_port = models.PositiveIntegerField(null=True, blank=True)
    smtp_host = models.CharField(max_length=253, blank=True)
    smtp_port = models.PositiveIntegerField(null=True, blank=True)
    legacy_imap_host = models.CharField(max_length=253, blank=True)
    legacy_imap_port = models.PositiveIntegerField(null=True, blank=True)


class EmailActivity(models.Model):
    class Direction(models.TextChoices):
        SENT = "sent", "Sent"
        RECEIVED = "received", "Received"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    contact = models.ForeignKey(Contact, null=True, blank=True, on_delete=models.SET_NULL)
    funding = models.ForeignKey(FundingOpportunity, null=True, blank=True, on_delete=models.SET_NULL)
    subject = models.CharField(max_length=250)
    body = models.TextField(null=True, blank=True)
    recipient = models.EmailField()
    sent_at = models.DateTimeField(default=timezone.now)
    direction = models.CharField(max_length=10, choices=Direction, default=Direction.SENT)
    remote_id = models.CharField(max_length=1024, null=True, blank=True)

    class Meta:
        ordering = ["-sent_at"]
        constraints = [models.UniqueConstraint(fields=["user", "remote_id"], name="unique_user_remote_email")]


class SalesDocument(models.Model):
    class Kind(models.TextChoices):
        QUOTE = "quote", "Quote"
        INVOICE = "invoice", "Invoice"

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        SENT = "sent", "Sent"
        ACCEPTED = "accepted", "Accepted"
        PAID = "paid", "Paid"
        VOID = "void", "Void"

    kind = models.CharField(max_length=10, choices=Kind)
    number = models.CharField(max_length=50, unique=True)
    company = models.ForeignKey(Company, null=True, blank=True, on_delete=models.SET_NULL)
    contact = models.ForeignKey(Contact, null=True, blank=True, on_delete=models.SET_NULL)
    deal = models.ForeignKey(Deal, null=True, blank=True, on_delete=models.SET_NULL)
    status = models.CharField(max_length=10, choices=Status, default=Status.DRAFT)
    issue_date = models.DateField(default=timezone.localdate)
    due_date = models.DateField(null=True, blank=True)
    tax_rate = models.DecimalField(max_digits=5, decimal_places=2, default=0, validators=[MinValueValidator(0)])
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.get_kind_display()} {self.number}"

    @property
    def subtotal(self):
        return sum((item.total for item in self.items.all()), Decimal("0.00"))

    @property
    def tax(self):
        return (self.subtotal * self.tax_rate / 100).quantize(Decimal("0.01"))

    @property
    def total(self):
        return self.subtotal + self.tax


class LineItem(models.Model):
    document = models.ForeignKey(SalesDocument, related_name="items", on_delete=models.CASCADE)
    description = models.CharField(max_length=250)
    quantity = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))])
    unit_price = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(0)])

    @property
    def total(self):
        return (self.quantity * self.unit_price).quantize(Decimal("0.01"))


class Attachment(models.Model):
    title = models.CharField(max_length=200)
    file = models.FileField(
        upload_to="attachments/%Y/%m/",
        validators=[FileExtensionValidator(["pdf", "doc", "docx", "xls", "xlsx", "png", "jpg", "jpeg", "txt"])],
    )
    contact = models.ForeignKey(Contact, null=True, blank=True, on_delete=models.CASCADE)
    company = models.ForeignKey(Company, null=True, blank=True, on_delete=models.CASCADE)
    deal = models.ForeignKey(Deal, null=True, blank=True, on_delete=models.CASCADE)
    document = models.ForeignKey(SalesDocument, null=True, blank=True, on_delete=models.CASCADE)
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)


class ApiToken(models.Model):
    PREFIX = "crm_"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, related_name="api_tokens", on_delete=models.CASCADE)
    name = models.CharField(max_length=100)
    key_prefix = models.CharField(max_length=16, editable=False)
    key_hash = models.CharField(max_length=64, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "API token"

    def __str__(self):
        return f"{self.name} ({self.key_prefix}…)"

    @staticmethod
    def hash_key(key):
        return hashlib.sha256(key.encode()).hexdigest()

    @classmethod
    def issue(cls, user, name):
        """Create a token and return (token, key); only the hash of the key is stored."""
        key = cls.PREFIX + secrets.token_urlsafe(32)
        token = cls.objects.create(user=user, name=name, key_prefix=key[:12], key_hash=cls.hash_key(key))
        return token, key
