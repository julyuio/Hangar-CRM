from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("crm", "0014_contact_status"),
    ]

    operations = [
        migrations.AddField(
            model_name="contact",
            name="temperature",
            field=models.CharField(
                blank=True,
                choices=[
                    ("frozen", "Frozen"),
                    ("cold", "Cold"),
                    ("warm", "Warm"),
                    ("hot", "Hot"),
                ],
                max_length=10,
            ),
        ),
    ]
