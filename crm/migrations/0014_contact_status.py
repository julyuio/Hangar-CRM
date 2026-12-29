from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("crm", "0013_contact_original_source"),
    ]

    operations = [
        migrations.AddField(
            model_name="contact",
            name="status",
            field=models.CharField(
                choices=[
                    ("new", "New"),
                    ("working", "Working"),
                    ("qualified", "Qualified"),
                    ("disqualified", "Disqualified"),
                    ("nurture", "Nurture"),
                    ("opportunity", "Opportunity"),
                ],
                default="new",
                max_length=20,
            ),
        ),
    ]
