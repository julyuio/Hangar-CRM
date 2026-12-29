from django.db import migrations
from django_countries import countries


def guess_locations(apps, schema_editor):
    Contact = apps.get_model("crm", "Contact")
    for contact in Contact.objects.using(schema_editor.connection.alias).filter(location="").exclude(email="").iterator():
        domain = contact.email.rpartition("@")[2].lower().rstrip(".")
        suffix = domain.rpartition(".")[2]
        code = "GB" if suffix == "uk" else suffix.upper()
        if len(suffix) == 2 and code in countries:
            Contact.objects.using(schema_editor.connection.alias).filter(pk=contact.pk, location="").update(location=code)


class Migration(migrations.Migration):
    dependencies = [("crm", "0005_contact_location_deal_currency")]
    operations = [migrations.RunPython(guess_locations, migrations.RunPython.noop)]
