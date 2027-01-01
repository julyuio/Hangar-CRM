"""Questions about deals, tasks and funding.

The model only supplies the subject and a keyword. Dates, statuses, priorities and "my" are a small
vocabulary, so Django reads them from the question itself.
"""
import calendar
import re
from datetime import date, datetime, time, timedelta

from django.conf import settings
from django.db.models import F, Q
from django.urls import reverse
from django.utils import timezone
from pydantic import BaseModel, ConfigDict

from ..currency import pipeline_total
from ..models import Deal, FundingOpportunity, Stage, Task
from .handlers import RESULT_LIMIT, HandlerError, _date, _singular

NUMBERS = {"a": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}
PERIODS = ("today", "tomorrow", "this week", "next week", "this month", "next month", "this year", "soon")
WITHIN = re.compile(
    rf"\b(?:next|coming|within|in)\s+(?:the\s+)?(?:next\s+)?(\d{{1,3}}|{'|'.join(NUMBERS)})\s+(day|week|month)s?\b"
)
OVERDUE = re.compile(r"\b(?:overdue|past due|late)\b")
AMOUNT = re.compile(r"\b(?:over|under|above|below|more than|less than|at least|at most)\s+\W?\d[\d,.]*\s?[km]?\b")
SYNONYMS = {"won": "won|win|winning", "lost": "lost|lose|losing"}
MINE = re.compile(r"\b(?:my|mine|do i have|i have|i need|i own|assigned to me|for me)\b")
MONTHS_AND_DAYS = (
    "january|february|march|april|june|july|august|september|october|november|december|"
    "monday|tuesday|wednesday|thursday|friday|saturday|sunday"
)
# Conditions the searches cannot apply; answering anyway would silently ignore them.
UNFILTERABLE = re.compile(
    rf"\b(?:yesterday|last|ago|since|before|after|between|later|quarter|q[1-4]|in may|{MONTHS_AND_DAYS}|"
    r"created|added|no (?:due|date|priority|value|owner)|\d+)\b"
)
# Words that describe the question rather than name something to look for.
GENERIC_WORDS = set(
    "a about all an and any are at be by can close closed closing complete completed contact contacts company "
    "companies current date deadline deadlines deal deals do done due expired expiring finished for from fund "
    "funding funds grant grants have high how i in is it items list low many me mine month much my need next "
    "normal of on open opportunities opportunity our outstanding overdue pending pipeline priority show status "
    "task tasks the there this to today todo tomorrow total us value vc we week what when which who with year "
    "expiry expire expires expiration soon urgent important submitted won win winning lost lose losing proposal exploring future qualified new "
    "stage biggest largest".split()
) | set(MONTHS_AND_DAYS.split("|"))


class RecordParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    about: str = ""
    mine: bool = False
    period: str = ""
    within_days: int | None = None
    state: str = ""
    priority: str = ""


class DealParams(RecordParams):
    stages: list[str] = []
    by_expiry: bool = False
    by_value: bool = False


class TaskParams(RecordParams):
    pass


class FundingParams(RecordParams):
    statuses: list[str] = []
    types: list[str] = []


def _has(text, pattern):
    return bool(re.search(rf"\b(?:{pattern})\b", text))


def _keyword(prompt, about):
    """Keep only the words of the model's keyword that name something and were actually asked."""
    asked = set(re.findall(r"\w+", prompt.lower()))
    words = re.findall(r"\w+", about) if isinstance(about, str) else []
    return " ".join(word for word in words if word.lower() in asked - GENERIC_WORDS)


def _common_filters(prompt, params):
    text = prompt.lower()
    amount = AMOUNT.search(text)
    if amount:
        raise HandlerError(f"I can't filter by amount (“{amount.group()}”) yet.")
    about = _keyword(prompt, params.get("about"))
    found = {"about": about, "mine": bool(MINE.search(text))}

    within = WITHIN.search(text)
    if within:
        number, unit = within.groups()
        number = int(NUMBERS.get(number, number))
        found["within_days"] = number * {"day": 1, "week": 7, "month": 30}[unit]
        text = WITHIN.sub(" ", text)
    elif OVERDUE.search(text):
        found["period"] = "overdue"
    else:
        found["period"] = next((period for period in PERIODS if _has(text, period)), "")

    if _has(text, "high priority|high-priority|urgent|important"):
        found["priority"] = "high"
    elif _has(text, "low priority|low-priority"):
        found["priority"] = "low"
    elif _has(text, "normal priority"):
        found["priority"] = "normal"

    for word in about.lower().split():
        text = re.sub(rf"\b{re.escape(word)}\b", " ", text)
    unknown = UNFILTERABLE.search(text)
    if unknown:
        raise HandlerError(
            f"I can't filter by “{unknown.group()}” yet. For dates, try overdue, today, tomorrow, "
            "soon, this or next week, this or next month, this year, or “in the next 30 days”."
        )
    return text, found


def _done_state(text):
    if _has(text, "all (?:the )?(?:tasks|funding)|including completed"):
        return "all"
    if _has(text, "not (?:yet )?(?:completed|complete|done|finished)|incomplete|unfinished"):
        return "open"
    return "completed" if _has(text, "completed|done|finished") else "open"


def deal_filters(prompt, params):
    text, found = _common_filters(prompt, params)
    stages = []
    for name in Stage.objects.values_list("name", flat=True):
        word = re.escape(name.lower())
        # "new deals" usually means recent ones, not the New stage.
        pattern = (
            rf"(?:in|at) (?:the )?{word}|{word} stage" if name.lower() == "new"
            else SYNONYMS.get(name.lower(), word)
        )
        if _has(text, pattern):
            stages.append(name)
    if _has(text, "expired"):
        state = "expired"
    elif _has(text, "closed"):
        state = "closed"
    elif stages or _has(text, "all (?:the |our |my )?deals"):
        state = "all"
    else:
        state = "open"
    return {
        **found, "state": state, "stages": stages,
        "by_expiry": _has(text, "expire|expires|expiring|expiry|expiration"),
        "by_value": _has(text, "biggest|largest|highest|most valuable|top"),
    }


def task_filters(prompt, params):
    text, found = _common_filters(prompt, params)
    return {**found, "state": _done_state(text)}


def funding_filters(prompt, params):
    text, found = _common_filters(prompt, params)
    statuses = [
        value for value in FundingOpportunity.Status.values
        if _has(text, "status (?:is )?open" if value == "open" else SYNONYMS.get(value, value))
    ]
    types = [value for value, pattern in (("grant", "grants?"), ("vc", "vcs?|venture")) if _has(text, pattern)]
    # A won or lost opportunity is usually also marked completed.
    state = "all" if statuses else _done_state(text)
    return {**found, "state": state, "statuses": statuses, "types": types}


def _period_range(period, today):
    if period == "today":
        return today, today
    if period == "tomorrow":
        return today + timedelta(days=1), today + timedelta(days=1)
    monday = today - timedelta(days=today.weekday())
    if period == "soon":
        return monday, monday + timedelta(days=13)
    if period.endswith("week"):
        start = monday + timedelta(weeks=period.startswith("next"))
        return start, start + timedelta(days=6)
    if period.endswith("month"):
        year, month = today.year, today.month
        if period.startswith("next"):
            year, month = (year + 1, 1) if month == 12 else (year, month + 1)
        return date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1])
    return date(today.year, 1, 1), date(today.year, 12, 31)


def _filter_dates(records, params, field, label, applied, is_datetime):
    today = timezone.localdate()
    if params.period == "overdue":
        before = timezone.now() if is_datetime else today
        applied.append((label, "overdue"))
        return records.filter(**{f"{field}__lt": before})
    if params.within_days:
        start, end = today, today + timedelta(days=params.within_days)
    elif params.period:
        start, end = _period_range(params.period, today)
    else:
        return records
    applied.append((label, _date(start) if start == end else f"{_date(start)} – {_date(end)}"))
    if is_datetime:
        start = timezone.make_aware(datetime.combine(start, time.min))
        end = timezone.make_aware(datetime.combine(end, time.max))
    return records.filter(**{f"{field}__range": (start, end)})


def _filter_common(records, user, params, fields, applied):
    for word in params.about.split():
        match = Q()
        for field in (*fields, "company__name", "company__tags", "contact__first_name", "contact__last_name"):
            match |= Q(**{f"{field}__icontains": _singular(word)})
        records = records.filter(match)
    if params.about:
        applied.append(("About", params.about))
    if params.mine:
        records = records.filter(owner=user)
        applied.append(("Owner", "you"))
    return records


def _result(noun, resource, records, applied, describe, **extra):
    total = records.count()
    return {
        "noun": noun if total == 1 else f"{noun.removesuffix('y')}ies" if noun.endswith("y") else f"{noun}s",
        "applied": applied,
        "total": total,
        "limit": RESULT_LIMIT,
        "items": [
            {
                "url": reverse("resource_detail", args=[resource, record.pk]),
                "name": str(record),
                "details": " · ".join(str(part) for part in describe(record) if part),
            }
            for record in records[:RESULT_LIMIT]
        ],
        **extra,
    }


def search_deals(user, params):
    today = timezone.localdate()
    records = Deal.objects.filter(archived=False).select_related("company", "contact", "stage")
    applied = []
    expired = Q(expected_expiration__lt=today)
    # "Open" matches the dashboard: not in a closed stage and not expired.
    state = {
        "open": Q(stage__is_closed=False) & ~expired,
        "closed": Q(stage__is_closed=True),
        "expired": Q(stage__is_closed=False) & expired,
    }.get(params.state)
    if state is not None:
        records = records.filter(state)
        applied.append(("State", params.state))
    if params.stages:
        records = records.filter(stage__name__in=params.stages)
        applied.append(("Stage", " or ".join(params.stages)))
    records = _filter_common(records, user, params, ("name",), applied)
    field, label = ("expected_expiration", "Expires") if params.by_expiry else ("expected_close", "Expected close")
    records = _filter_dates(records, params, field, label, applied, is_datetime=False)
    records = records.order_by("-value" if params.by_value else F(field).asc(nulls_last=True), "name", "pk")

    value, missing = pipeline_total(records, settings.CRM_REPORTING_CURRENCY)
    return _result(
        "deal", "deals", records, applied,
        lambda deal: (
            deal.company, deal.stage, f"{deal.value:,.0f} {deal.currency}".strip(),
            deal.expected_close and f"closes {_date(deal.expected_close)}",
            params.by_expiry and f"expires {_date(deal.expected_expiration)}",
        ),
        value=None if value is None else f"{value:,} {settings.CRM_REPORTING_CURRENCY}",
        missing_currencies=", ".join(currency or "no currency" for currency in missing),
    )


def _open_items(model, user, params, applied, fields):
    records = model.objects.filter(archived=False).select_related("company", "contact")
    if params.state != "all":
        records = records.filter(completed=params.state == "completed")
        applied.append(("State", params.state))
    if params.priority:
        records = records.filter(priority=params.priority)
        applied.append(("Priority", params.priority))
    records = _filter_common(records, user, params, fields, applied)
    records = _filter_dates(records, params, "due_at", "Due", applied, is_datetime=True)
    return records.order_by(F("due_at").asc(nulls_last=True), "title", "pk")


def _due(record):
    return f"due {_date(timezone.localtime(record.due_at))}" if record.due_at else "no due date"


def search_tasks(user, params):
    applied = []
    records = _open_items(Task, user, params, applied, ("title", "description", "deal__name"))
    return _result(
        "task", "tasks", records, applied,
        lambda task: (
            _due(task), task.priority != "normal" and f"{task.priority} priority", task.contact, task.company,
        ),
    )


def search_funding(user, params):
    applied = []
    records = _open_items(FundingOpportunity, user, params, applied, ("title", "description", "deal__name"))
    if params.statuses:
        records = records.filter(status__in=params.statuses)
        applied.append(("Status", " or ".join(params.statuses)))
    if params.types:
        records = records.filter(type__in=params.types)
        applied.append(("Type", " or ".join(params.types)))
    return _result(
        "funding opportunity", "funding", records, applied,
        lambda item: (item.get_type_display(), item.get_status_display(), _due(item), item.company),
    )
