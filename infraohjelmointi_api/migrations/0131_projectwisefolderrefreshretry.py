from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("infraohjelmointi_api", "0130_projectwisefolderrefreshstate"),
    ]

    operations = [
        migrations.CreateModel(
            name="ProjectWiseFolderRefreshRetry",
            fields=[
                ("hkrId", models.PositiveBigIntegerField(primary_key=True, serialize=False)),
                ("retryAfter", models.DateTimeField(db_index=True)),
            ],
        ),
    ]