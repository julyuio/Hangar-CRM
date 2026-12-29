from django.db import migrations


def set_new_contacts_to_cold(apps, schema_editor):
    Contact = apps.get_model("crm", "Contact")
    Contact.objects.filter(status="new", temperature="").update(temperature="cold")


class Migration(migrations.Migration):

    dependencies = [
        ("crm", "0016_alter_contact_temperature"),
    ]

    operations = [
        migrations.RunPython(set_new_contacts_to_cold, migrations.RunPython.noop),
    ]
