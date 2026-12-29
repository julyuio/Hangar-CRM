"""Registry of the questions the assistant can answer, and the routing step that picks one.

The model only chooses an intent and its parameters; Django validates them and runs a fixed handler.
To add a question type, add a handler, a result template and an entry in INTENTS.

The first model call picks the subject. Contacts have many free-text filters, so a second call
extracts them; for the other subjects the first call's keyword is enough.
"""
import json
from dataclasses import dataclass
from datetime import date
from typing import Annotated, Callable, Literal

from django.utils import timezone
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from . import checks, handlers, ollama, records

UNSUPPORTED = "unsupported"


Keyword = Annotated[str, Field(min_length=2, max_length=50)]


class SearchParams(BaseModel):
    """Every filter is optional; no filters means all active contacts."""

    # An unknown key is an error, so that a condition is never silently dropped.
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    temperatures: list[Literal["hot", "warm", "cold", "frozen"]] = []
    statuses: list[Literal["new", "working", "qualified", "disqualified", "nurture", "opportunity"]] = []
    company_or_tag: list[Keyword] = Field([], description="Company names, industries or tags.")
    name: Keyword | None = Field(None, description="A person's name.")
    country: Keyword | None = Field(None, description="Country name in English or ISO code.")
    job_title: Keyword | None = None
    not_emailed_days: int | None = Field(None, ge=1, le=365, description="Not emailed in this many days.")
    added_within_days: int | None = Field(None, ge=1, le=3650, description="Added in the last N days.")
    added_since: date | None = Field(None, description="Added on or after this date (YYYY-MM-DD).")

    @model_validator(mode="before")
    @classmethod
    def drop_empty(cls, data):
        # Models often send "", 0, [] or null for filters they are not using.
        if not isinstance(data, dict):
            return data
        return {key: value for key, value in data.items() if value not in (None, "", [], 0)}

    @field_validator("temperatures", "statuses", mode="before")
    @classmethod
    def lowercase(cls, value):
        if not isinstance(value, list):
            return value
        return [item.lower() if isinstance(item, str) else item for item in value]


@dataclass(frozen=True)
class Intent:
    description: str
    params: type[BaseModel]
    handler: Callable
    template: str
    examples: tuple[str, ...]
    guidance: str = ""
    permission: str | None = None
    complete: Callable | None = None
    excludes: Callable | None = checks.excludes_something
    # Whether a second model call is needed to extract the params.
    detailed: bool = False


INTENTS = {
    "search_contacts": Intent(
        description="List or count contacts, combining any of the filters.",
        params=SearchParams,
        handler=handlers.search_contacts,
        template="crm/partials/assistant_contact_search.html",
        examples=(
            "Which contacts are warm and qualified?",
            "Hot contacts at airlines I haven't emailed in a month",
            "Who has gone cold in the last 6 weeks?",
        ),
        detailed=True,
        guidance=(
            "Include only the filters the user asks for, and omit all others, but include every condition "
            "they state. If the request needs a condition that no filter covers, choose unsupported. "
            'Deals, tasks and phone numbers are not filters ("opportunity" is a contact status, not a deal). '
            "company_or_tag holds only keywords (e.g. \"airline\", \"MRO\", \"Egypt Air\"), never words like "
            '"company" or "contacts". '
            "not_emailed_days is for contacts not emailed or contacted, neglected or gone quiet: "
            "1 week = 7, 1 month = 30, 1 year = 365; use 30 when no period is given. "
            'The phrases "gone cold" and "gone quiet" always mean not_emailed_days, never temperatures; '
            'but "who is cold?" means temperatures. '
            "For contacts added in the last N days, weeks or months use added_within_days; for "
            "\"this year\", \"this month\" or \"since <date>\" use added_since.\n"
            "Examples:\n"
            '"cold leads that are nurture, tagged VIP, in France" -> {"intent": "search_contacts", "params": '
            '{"temperatures": ["cold"], "statuses": ["nurture"], "company_or_tag": ["VIP"], "country": "France"}}\n'
            '"hot and working banking people not contacted in 3 weeks" -> {"intent": "search_contacts", "params": '
            '{"temperatures": ["hot"], "statuses": ["working"], "company_or_tag": ["banking"], '
            '"not_emailed_days": 21}}\n'
            '"who has gone quiet?" -> {"intent": "search_contacts", "params": {"not_emailed_days": 30}}\n'
            '"how many people are in the database?" -> {"intent": "search_contacts", "params": {}}\n'
            '"draft a message to my new contacts" -> {"intent": "unsupported", "params": {}}\n'
            '"contacts with an overdue task" -> {"intent": "unsupported", "params": {}}'
        ),
        complete=checks.complete_filters,
    ),
    "search_deals": Intent(
        description="Deals and the sales pipeline: which deals, their value, stage or closing date.",
        params=records.DealParams,
        handler=records.search_deals,
        template="crm/partials/assistant_record_search.html",
        examples=("Which deals are closing this month?", "What is the total value of open deals?"),
        complete=records.deal_filters,
    ),
    "search_tasks": Intent(
        description="Tasks, to-dos and reminders: what needs doing and when.",
        params=records.TaskParams,
        handler=records.search_tasks,
        template="crm/partials/assistant_record_search.html",
        examples=("What are my overdue tasks?", "Which tasks are due this week?"),
        complete=records.task_filters,
    ),
    "search_funding": Intent(
        description="Funding opportunities: grants, VC, calls for proposals and their deadlines.",
        params=records.FundingParams,
        handler=records.search_funding,
        template="crm/partials/assistant_record_search.html",
        examples=("Which grants are due in the next 30 days?",),
        complete=records.funding_filters,
    ),
}

ROUTER_SCHEMA = {
    "type": "object",
    "properties": {
        "intent": {"type": "string", "enum": [*INTENTS, UNSUPPORTED]},
        "about": {"type": "string"},
    },
    "required": ["intent", "about"],
}


@dataclass
class Result:
    template: str
    context: dict


def router_prompt():
    lines = [
        "You choose what a question to a CRM assistant is about.",
        'Reply only with JSON: {"intent": <name>, "about": <keyword>}.',
        "about is a company, person, project or topic named in the question, otherwise an empty string.",
        "Intents:",
    ]
    lines += [f"- {name}: {intent.description}" for name, intent in INTENTS.items()]
    lines += [
        f"- {UNSUPPORTED}: anything else, including every request to delete, change, create, write or send "
        "something, questions about emails, quotes or invoices, and questions that need two subjects at once "
        "(such as contacts that have open deals).",
        "Examples:",
        '"anything to do for Acme?" -> {"intent": "search_tasks", "about": "Acme"}',
        '"how big is the pipeline?" -> {"intent": "search_deals", "about": ""}',
        '"which leads are hot?" -> {"intent": "search_contacts", "about": ""}',
        '"contacts with an overdue task" -> {"intent": "unsupported", "about": ""}',
    ]
    return "\n".join(lines)


def params_prompt(name):
    intent = INTENTS[name]
    params = json.dumps(intent.params.model_json_schema().get("properties", {}))
    return "\n".join([
        "You extract search filters for a CRM assistant.",
        f"Today is {timezone.localdate().isoformat()}.",
        'Reply only with JSON: {"intent": <name>, "params": {...}}.',
        "Supported intents:",
        f"- {name}: {intent.description} params: {params}. {intent.guidance}",
        f"- {UNSUPPORTED}: anything else, including every request to delete, change, create or send something. "
        "params: {}.",
    ])


def params_schema(name):
    return {
        "type": "object",
        "properties": {
            "intent": {"type": "string", "enum": [name, UNSUPPORTED]},
            "params": INTENTS[name].params.model_json_schema(),
        },
        "required": ["intent", "params"],
    }


def _ask(system, prompt, schema):
    return ollama.chat_json([{"role": "system", "content": system}, {"role": "user", "content": prompt}], schema)


def _unsupported():
    return Result("crm/partials/assistant_unsupported.html", {"examples": example_prompts()})


def example_prompts():
    return [example for intent in INTENTS.values() for example in intent.examples]


def error(message):
    return Result("crm/partials/assistant_error.html", {"message": message})


def run(user, prompt):
    try:
        choice = _ask(router_prompt(), prompt, ROUTER_SCHEMA)
        name = choice.get("intent")
        intent = INTENTS.get(name)
        if intent is None:
            return _unsupported()
        if intent.permission and not user.has_perm(intent.permission):
            return error("You do not have permission to perform this action.")
        if intent.excludes and intent.excludes(prompt):
            return error("I can't exclude things yet. Try asking for what you do want to see.")
        raw_params = {"about": choice.get("about")}
        if intent.detailed:
            details = _ask(params_prompt(name), prompt, params_schema(name))
            if details.get("intent") != name:
                return _unsupported()
            raw_params = details.get("params")
    except ollama.AssistantError as exc:
        return error(str(exc))
    raw_params = raw_params if isinstance(raw_params, dict) else {}
    try:
        if intent.complete:
            raw_params = intent.complete(prompt, raw_params)
        params = intent.params.model_validate(raw_params)
    except handlers.HandlerError as exc:
        return error(str(exc))
    except ValidationError as exc:
        details = "; ".join(f"{'.'.join(map(str, item['loc'])) or 'request'}: {item['msg']}" for item in exc.errors())
        return error(f"I understood the question but couldn't use the details ({details}).")
    try:
        return Result(intent.template, intent.handler(user, params))
    except handlers.HandlerError as exc:
        return error(str(exc))
