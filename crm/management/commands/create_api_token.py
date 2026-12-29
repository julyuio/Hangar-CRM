from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from crm.models import ApiToken


class Command(BaseCommand):
    help = "Issue an API token for a user. The key is displayed only once."

    def add_arguments(self, parser):
        parser.add_argument("username")
        parser.add_argument("--name", default="API token", help="Label used to identify the token")

    def handle(self, *args, username, name, **options):
        user = get_user_model().objects.filter(username=username, is_active=True).first()
        if user is None:
            raise CommandError(f"No active user named {username!r}.")
        _, key = ApiToken.issue(user, name[:100])
        self.stdout.write(key)
