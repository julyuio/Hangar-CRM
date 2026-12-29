from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import render
from django.views.decorators.http import require_POST

from . import intents

MAX_PROMPT_LENGTH = 500


@login_required
@require_POST
def assistant(request):
    if not settings.ASSISTANT_ENABLED:
        raise Http404
    prompt = request.POST.get("prompt", "").strip()
    if not prompt:
        result = intents.error("Type a question first.")
    elif len(prompt) > MAX_PROMPT_LENGTH:
        result = intents.error(f"Questions can be at most {MAX_PROMPT_LENGTH} characters.")
    else:
        result = intents.run(request.user, prompt)
    return render(request, result.template, {"prompt": prompt, **result.context})


def assistant_settings(request):
    if not settings.ASSISTANT_ENABLED:
        return {"assistant_enabled": False}
    return {"assistant_enabled": True, "assistant_examples": intents.example_prompts()}
