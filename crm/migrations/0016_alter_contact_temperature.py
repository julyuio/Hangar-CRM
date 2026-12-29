from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("crm", "0015_contact_temperature"),
    ]

    operations = [
        migrations.AlterField(
            model_name="contact",
            name="temperature",
            field=models.CharField(
                blank=True,
                choices=[
                    ("frozen", "🧊🧊 Frozen"),
                    ("cold", "❄️ Cold"),
                    ("warm", "🌡️ Warm"),
                    ("hot", "🔥 Hot"),
                ],
                max_length=10,
            ),
        ),
    ]
