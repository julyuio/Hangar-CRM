from django.conf import settings
from django.core.mail import send_mail
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from crm.models import Task


class Command(BaseCommand):
    help = "Send due task reminders. Run a single instance periodically from a scheduler."

    def handle(self, *args, **options):
        if settings.EMAIL_BACKEND == "django.core.mail.backends.console.EmailBackend":
            raise CommandError("Configure a real email backend before sending reminders.")
        tasks = Task.objects.filter(
            completed=False, archived=False, remind_at__lte=timezone.now(), reminded_at__isnull=True
        ).select_related("owner")
        failed = 0
        sent = 0
        for task in tasks:
            if not task.owner.email:
                self.stderr.write(f"Task {task.pk}: owner has no email address.")
                failed += 1
                continue
            try:
                result = send_mail(
                    f"CRM reminder: {task.title}",
                    f"Your task is due {task.due_at or 'at an unspecified time'}.\n\n{task.description}",
                    settings.DEFAULT_FROM_EMAIL,
                    [task.owner.email],
                    fail_silently=False,
                )
                if result != 1:
                    raise ValueError("The email backend did not confirm delivery.")
                task.reminded_at = timezone.now()
                task.save(update_fields=["reminded_at"])
                sent += 1
            except (SMTPException, OSError, ValueError) as exc:
                self.stderr.write(f"Task {task.pk}: reminder failed: {exc}")
                failed += 1
        self.stdout.write(f"Sent {sent} reminder(s); {failed} failed.")
        if failed:
            raise CommandError("Some reminders failed; check the errors above.")
from smtplib import SMTPException

