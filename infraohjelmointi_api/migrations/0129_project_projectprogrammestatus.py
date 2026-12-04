from django.db import migrations, models


def backfill_project_programme_status(apps, schema_editor):
    project = apps.get_model("infraohjelmointi_api", "Project")
    programme = apps.get_model("infraohjelmointi_api", "ProjectProgramme")
    using = schema_editor.connection.alias
    projects = project.objects.using(using)
    programmes = programme.objects.using(using)
    projects.update(projectProgrammeStatus="NOT_STARTED")
    projects.filter(
        pk__in=programmes.filter(
            status="DRAFT", briefProjectProgramme=False
        ).values("project_id")
    ).update(projectProgrammeStatus="IN_PROGRESS")
    projects.filter(
        pk__in=programmes.filter(status="COMPLETE").values("project_id")
    ).update(projectProgrammeStatus="READY")


class Migration(migrations.Migration):
    dependencies = [
        ("infraohjelmointi_api", "0128_add_pikku_huopalahti_subdivisions"),
    ]

    operations = [
        migrations.AddField(
            model_name="project",
            name="projectProgrammeStatus",
            field=models.CharField(
                choices=[
                    ("NOT_STARTED", "ei aloitettu"),
                    ("IN_PROGRESS", "k\u00e4ynniss\u00e4"),
                    ("READY", "valmis"),
                ],
                default="NOT_STARTED",
                editable=False,
                max_length=20,
            ),
        ),
        migrations.RunPython(
            backfill_project_programme_status, migrations.RunPython.noop
        ),
    ]