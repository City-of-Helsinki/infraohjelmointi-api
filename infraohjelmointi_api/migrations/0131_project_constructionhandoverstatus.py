from django.db import migrations, models
from django.db.models import OuterRef, Subquery


def backfill_handover_status(apps, schema_editor):
    project = apps.get_model("infraohjelmointi_api", "Project")
    handover = apps.get_model("infraohjelmointi_api", "ConstructionHandover")
    using = schema_editor.connection.alias
    handovers = handover.objects.using(using).filter(project_id=OuterRef("pk"))
    active = handovers.exclude(status="MOVED_TO_CONSTRUCTION_PREPARATION").order_by(
        "-createdDate", "-pk"
    )
    projects = project.objects.using(using)
    projects.update(constructionHandoverStatus="NOT_STARTED")
    projects.filter(pk__in=handover.objects.using(using).values("project_id")).update(
        constructionHandoverStatus="READY"
    )
    projects.annotate(active_status=Subquery(active.values("status")[:1])).filter(
        active_status__in=["DRAFT", "SUBMITTED_TO_PROGRAMMER"]
    ).update(constructionHandoverStatus="STARTED")


class Migration(migrations.Migration):
    dependencies = [
        ("infraohjelmointi_api", "0130_project_pwinstanceid"),
    ]

    operations = [
        migrations.AddField(
            model_name="project",
            name="constructionHandoverStatus",
            field=models.CharField(
                choices=[
                    ("NOT_STARTED", "ei aloitettu"),
                    ("STARTED", "aloitettu"),
                    ("READY", "valmis"),
                ],
                default="NOT_STARTED",
                editable=False,
                max_length=20,
            ),
        ),
        migrations.RunPython(backfill_handover_status, migrations.RunPython.noop),
    ]