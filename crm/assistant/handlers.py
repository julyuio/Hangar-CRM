from datetime import timedelta

from django.db.models import F, OuterRef, Q, Subquery
from django.utils import timezone
from django_countries import countries

from ..models import Contact, EmailActivity

RESULT_LIMIT = 50
COUNTRY_ALIASES = {"UK": "GB"}


class HandlerError(Exception):
    pass


def _country_code(value):
    value = COUNTRY_ALIASES.get(value.upper(), value)
    code = countries.alpha2(value) or countries.by_name(value, insensitive=True)
    if not code:
        raise HandlerError(f"I don't recognise the country “{value}”.")
    return code


def _temperature_filter(temperatures):
    # Same rule as Contact.effective_temperature, applied without updating records.
    aged = Q(
        status=Contact.Status.NEW, temperature=Contact.Temperature.COLD,
        created_at__lte=timezone.now() - timedelta(days=30),
    )
    match = Q()
    for value in temperatures:
        if value == Contact.Temperature.FROZEN:
            match |= Q(temperature=value) | aged
        elif value == Contact.Temperature.COLD:
            match |= Q(temperature=value) & ~aged
        else:
            match |= Q(temperature=value)
    return match


def _singular(term):
    # So that "airlines" also matches "airline".
    return term[:-1] if len(term) > 3 and term.lower().endswith("s") else term


def _date(value):
    return f"{value:%-d %b %Y}"


def search_contacts(user, params):
    """Active contacts matching every given filter; values within one filter match any."""
    now = timezone.now()
    records = Contact.objects.filter(archived=False)
    applied = []

    if params.temperatures:
        records = records.filter(_temperature_filter(params.temperatures))
        applied.append(("Temperature", " or ".join(params.temperatures)))
    if params.statuses:
        records = records.filter(status__in=params.statuses)
        applied.append(("Status", " or ".join(params.statuses)))
    if params.company_or_tag:
        match = Q()
        for term in params.company_or_tag:
            needle = _singular(term)
            match |= (
                Q(company__name__icontains=needle) | Q(company__tags__icontains=needle) | Q(tags__icontains=needle)
            )
        records = records.filter(match)
        applied.append(("Company or tag", " or ".join(params.company_or_tag)))
    if params.name:
        for word in params.name.split():
            records = records.filter(Q(first_name__icontains=word) | Q(last_name__icontains=word))
        applied.append(("Name", params.name))
    if params.country:
        code = _country_code(params.country)
        records = records.filter(location=code)
        applied.append(("Country", countries.name(code)))
    if params.job_title:
        records = records.filter(job_title__icontains=_singular(params.job_title))
        applied.append(("Job title", params.job_title))
    if params.added_within_days:
        since = now - timedelta(days=params.added_within_days)
        records = records.filter(created_at__gte=since)
        applied.append(("Added since", _date(timezone.localtime(since))))
    if params.added_since:
        records = records.filter(created_at__date__gte=params.added_since)
        applied.append(("Added since", _date(params.added_since)))

    ordering = ["first_name", "last_name", "pk"]
    never_total = recent_total = None
    days = params.not_emailed_days
    if days:
        cutoff = now - timedelta(days=days)
        last_sent = (
            EmailActivity.objects
            .filter(contact=OuterRef("pk"), user=user, direction=EmailActivity.Direction.SENT)
            .order_by("-sent_at")
            .values("sent_at")[:1]
        )
        records = records.annotate(last_sent=Subquery(last_sent))
        records = records.filter(Q(last_sent__lt=cutoff) | Q(last_sent__isnull=True))
        # A contact added after the cutoff has not had the chance to go quiet yet.
        recent_total = records.filter(created_at__gte=cutoff).count()
        records = records.filter(created_at__lt=cutoff)
        never_total = records.filter(last_sent__isnull=True).count()
        ordering.insert(0, F("last_sent").asc(nulls_first=True))
        applied.append(("Not emailed by you since", _date(timezone.localtime(cutoff))))

    records = records.select_related("company").order_by(*ordering)
    return {
        "applied": applied,
        "total": records.count(),
        "contacts": records[:RESULT_LIMIT],
        "limit": RESULT_LIMIT,
        "days": days,
        "never_total": never_total,
        "recent_total": recent_total,
    }
