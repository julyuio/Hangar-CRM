"""Checks on the model's filters for the words Django can recognise without it.

Small models sometimes drop one condition of several, which would silently widen the answer.
"""
import re

from ..models import Company, Contact

TEMPERATURES = ("hot", "warm", "cold", "frozen")
# "new", "working" and "opportunity" are left to the model: they are also everyday words.
STATUSES = ("qualified", "disqualified", "nurture")
GONE_QUIET = re.compile(r"\bgone\s+(?:cold|quiet)\b")


def _known_tags():
    tags = {}
    for model in (Contact, Company):
        for value in model.objects.filter(archived=False).exclude(tags="").values_list("tags", flat=True):
            tags.update({tag.strip().lower(): tag.strip() for tag in value.split(",") if len(tag.strip()) > 1})
    return tags


def _mentions(text, word):
    return re.search(rf"(?<!\w){re.escape(word)}s?(?!\w)", text)


def excludes_something(prompt):
    """Whether the question asks to leave something out, which the search cannot do."""
    text = prompt.lower()
    if re.search(r"\b(?:except|excluding|without|other than)\b", text):
        return True
    words = "|".join(map(re.escape, (
        *TEMPERATURES, *STATUSES, "new", "working", "won", "lost", "submitted", "grant", "vc", "overdue", "high",
        "low", "mine", *_known_tags(),
    )))
    return bool(re.search(
        rf"(?:\bnot|\bnon|n't)[\s-]+(?:(?:a|an|the)\s+)?(?:(?:{words})s?(?!\w)|(?:from|in)\s+(?!the\b|over\b|a\b|\d))",
        text,
    ))


def complete_filters(prompt, params):
    text = prompt.lower()
    params = dict(params)
    found = {name: list(params.get(name) or []) for name in ("temperatures", "statuses", "company_or_tag")}

    if GONE_QUIET.search(text):
        text = GONE_QUIET.sub(" ", text)
        params["not_emailed_days"] = params.get("not_emailed_days") or 30
        found["temperatures"] = [value for value in found["temperatures"] if str(value).lower() != "cold"]

    for name, words in (("temperatures", TEMPERATURES), ("statuses", STATUSES)):
        given = {str(value).lower() for value in found[name]}
        found[name] += [word for word in words if word not in given and _mentions(text, word)]

    used = " ".join(str(value) for value in (*found["company_or_tag"], params.get("name"), params.get("job_title")))
    for lower, tag in _known_tags().items():
        if _mentions(text, lower) and lower.rstrip("s") not in used.lower():
            found["company_or_tag"].append(tag)

    return {**params, **found}
