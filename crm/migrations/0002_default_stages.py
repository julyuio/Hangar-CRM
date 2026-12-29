from django.db import migrations


def create_stages(apps, schema_editor):
    Stage = apps.get_model("crm", "Stage")
    for position, name, is_closed in [
        (10, "New", False),
        (20, "Qualified", False),
        (30, "Proposal", False),
        (40, "Won", True),
        (50, "Lost", True),
    ]:
        Stage.objects.get_or_create(name=name, defaults={"position": position, "is_closed": is_closed})


class Migration(migrations.Migration):
    dependencies = [("crm", "0001_initial")]
    operations = [migrations.RunPython(create_stages, migrations.RunPython.noop)]
