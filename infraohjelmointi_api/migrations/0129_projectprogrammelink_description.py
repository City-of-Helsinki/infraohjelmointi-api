from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("infraohjelmointi_api", "0128_add_pikku_huopalahti_subdivisions"),
    ]

    operations = [
        migrations.AlterField(
            model_name="projectprogrammelink",
            name="value",
            field=models.CharField(help_text="link URL-address", max_length=500),
        ),
        migrations.AddField(
            model_name="projectprogrammelink",
            name="description",
            field=models.TextField(blank=True, default=""),
        ),
    ]