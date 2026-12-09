from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("infraohjelmointi_api", "0129_projectprogrammelink_description"),
    ]

    operations = [
        migrations.AddField(
            model_name="project",
            name="pwInstanceId",
            field=models.CharField(blank=True, max_length=256),
        ),
    ]