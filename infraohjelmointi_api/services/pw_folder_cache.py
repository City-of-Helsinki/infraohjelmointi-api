from infraohjelmointi_api.models import Project


def valid_pw_instance_id(value):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 256


def cache_pw_folder_id(project_id, hkr_id, previous_id, pw_project):
    instance_id = pw_project.get("instanceId") if isinstance(pw_project, dict) else None
    if pw_project is not None and not valid_pw_instance_id(instance_id):
        return False
    if instance_id == previous_id:
        return False
    return bool(Project.objects.filter(
        pk=project_id, hkrId=hkr_id, pwInstanceId=previous_id
    ).update(pwInstanceId=instance_id))