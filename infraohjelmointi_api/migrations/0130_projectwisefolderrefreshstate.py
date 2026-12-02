from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("infraohjelmointi_api", "0129_project_pw_folder_cache"),
    ]

    operations = [
        migrations.CreateModel(
            name="ProjectWiseFolderRefreshState",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("lastHkrId", models.PositiveBigIntegerField(blank=True, null=True)),
            ],
        ),
    ]