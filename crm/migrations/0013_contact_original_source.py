from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("crm", "0012_deal_archived"),
    ]

    operations = [
        migrations.AddField(
            model_name="contact",
            name="original_source",
            field=models.CharField(
                blank=True,
                choices=[
                    ("organic_search", "Organic search"),
                    ("paid_search", "Paid search"),
                    ("referral", "Referral"),
                    ("event", "Event"),
                    ("website", "Website"),
                    ("partner", "Partner"),
                    ("direct", "Direct"),
                    ("instagram", "Instagram"),
                ],
                max_length=20,
            ),
        ),
    ]
