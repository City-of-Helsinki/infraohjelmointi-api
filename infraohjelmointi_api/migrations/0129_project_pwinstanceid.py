from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("infraohjelmointi_api", "0128_add_pikku_huopalahti_subdivisions"),
    ]

    operations = [
        migrations.AddField(
            model_name="project",
            name="pwInstanceId",
            field=models.CharField(blank=True, max_length=256, null=True),
        ),
    ]