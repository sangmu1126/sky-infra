"""Archive the two personal Sky databases and restore them from pinned snapshots."""

import json
import os
import re
import tempfile
import time
from pathlib import Path


DATABASES = {
    "state": ("sky-personal-state", "module.state_db.aws_db_instance.this"),
    "workload": ("sky-personal-workload-pool", "module.workload_pool[0].aws_db_instance.this"),
}


def archive_paths(root):
    return root / "sky-database-archive.json", root / "sky-database-archive.auto.tfvars.json"


def write_json(root, path, value):
    with tempfile.NamedTemporaryFile(mode="w", dir=root, prefix=".sky-runtime-", delete=False) as stream:
        json.dump(value, stream, indent=2)
        stream.write("\n")
    os.replace(stream.name, path)


def instances(aws, env):
    owned = {name for name, _ in DATABASES.values()}
    return {
        record["DBInstanceIdentifier"]: record
        for record in aws(env, "rds", "describe-db-instances")["DBInstances"]
        if record["DBInstanceIdentifier"] in owned
    }


def instance_binding(item):
    return {
        "endpoint": item["Endpoint"]["Address"],
        "subnet": item["DBSubnetGroup"]["DBSubnetGroupName"],
        "groups": sorted(group["VpcSecurityGroupId"] for group in item["VpcSecurityGroups"]),
        "parameters": sorted(group["DBParameterGroupName"] for group in item["DBParameterGroups"]),
        "class": item["DBInstanceClass"],
        "kms_key": item["KmsKeyId"],
    }


def controlled_instance(item):
    tags = {tag["Key"]: tag["Value"] for tag in item["TagList"]}
    return (
        tags.get("sky:environment") == "personal"
        and tags.get("sky:managed-by") == "sky-infra"
        and item["Engine"] == "postgres"
        and item["PubliclyAccessible"] is False
        and item["StorageEncrypted"] is True
        and item["DeletionProtection"] is True
        and item.get("MasterUserSecret", {}).get("SecretStatus") == "active"
    )


def verify_snapshot(aws, env, *, account, region, name, snapshot_id, source_id):
    if not re.fullmatch(re.escape(name) + r"-archive-[0-9]{8}", snapshot_id):
        raise ValueError(f"{name}: invalid archive snapshot name")
    result = aws(env, "rds", "describe-db-snapshots", "--db-snapshot-identifier", snapshot_id)
    records = result["DBSnapshots"]
    if len(records) != 1:
        raise ValueError(f"{snapshot_id}: expected exactly one snapshot")
    snapshot = records[0]
    tags = {tag["Key"]: tag["Value"] for tag in snapshot.get("TagList", [])}
    if not (
        snapshot["DBSnapshotArn"] == f"arn:aws:rds:{region}:{account}:snapshot:{snapshot_id}"
        and snapshot["DBInstanceIdentifier"] == name
        and snapshot["DbiResourceId"] == source_id
        and snapshot["SnapshotType"] == "manual"
        and snapshot["Status"] == "available"
        and snapshot["Encrypted"] is True
        and tags.get("sky:purpose") == "personal-runtime-archive"
    ):
        raise ValueError(f"{snapshot_id}: archived snapshot identity or state mismatch")
    return snapshot


def read_archive(root, account, region):
    path, control = archive_paths(root)
    if not control.exists() or json.loads(control.read_text()).get("sky_db_archive_frozen") is not True:
        return None
    archive = json.loads(path.read_text())
    if (
        archive.get("version") != 1 or archive.get("account") != account or archive.get("region") != region
        or set(archive["databases"]) != set(DATABASES)
    ):
        raise ValueError("Personal Sky DB archive manifest mismatch.")
    return archive["databases"]


def prepare_archive(aws, env, root, account, region, archive_date):
    path, control = archive_paths(root)
    archived = read_archive(root, account, region)
    if archived is not None:
        if any(archived[key]["snapshot"] != f"{name}-archive-{archive_date}"
               for key, (name, _) in DATABASES.items()):
            raise ValueError("Existing archive uses another date.")
        return archived
    found = instances(aws, env)
    records = {}
    for key, (name, _) in DATABASES.items():
        item = found[name]
        if item["DBInstanceStatus"] != "available" or not controlled_instance(item):
            raise ValueError(f"{name}: expected the protected personal database to be available")
        snapshot_id = f"{name}-archive-{archive_date}"
        verify_snapshot(
            aws, env, account=account, region=region, name=name,
            snapshot_id=snapshot_id, source_id=item["DbiResourceId"],
        )
        records[key] = {
            "source_id": item["DbiResourceId"],
            "snapshot": snapshot_id,
            "binding": instance_binding(item),
        }
    write_json(root, path, {"version": 1, "account": account, "region": region, "databases": records})
    write_json(root, control, {"sky_db_archive_frozen": True})
    return records


def remove_archived(aws, env, root, account, region, archive_date):
    archived = prepare_archive(aws, env, root, account, region, archive_date)
    found = instances(aws, env)
    for key, (name, _) in DATABASES.items():
        record = archived[key]
        verify_snapshot(
            aws, env, account=account, region=region, name=name,
            snapshot_id=record["snapshot"], source_id=record["source_id"],
        )
        if name not in found:
            continue
        item = found[name]
        if item["DbiResourceId"] != record["source_id"] or instance_binding(item) != record["binding"]:
            raise ValueError(f"{name}: source matches neither archived identity nor network")
        if item["DBInstanceStatus"] == "deleting":
            continue
        if item["DBInstanceStatus"] != "available":
            raise ValueError(f"{name}: unexpected state for archive deletion")
        if item["DeletionProtection"]:
            if not controlled_instance(item):
                raise ValueError(f"{name}: source controls mismatch")
            aws(env, "rds", "modify-db-instance", "--db-instance-identifier", name,
                "--no-deletion-protection", "--apply-immediately")
        for attempt in range(12):
            current = instances(aws, env)[name]
            if current["DbiResourceId"] != record["source_id"]:
                raise ValueError(f"{name}: instance changed before deletion")
            if not current["DeletionProtection"] and current["DBInstanceStatus"] == "available":
                break
            if attempt == 11:
                raise ValueError(f"{name}: AWS has not completed the deletion-protection change")
            time.sleep(5)
        aws(env, "rds", "delete-db-instance", "--db-instance-identifier", name,
            "--skip-final-snapshot", "--delete-automated-backups")
        print(f"{name} 삭제 요청 완료. 확인한 수동 스냅샷: {record['snapshot']}", flush=True)
    for name in found:
        aws(env, "rds", "wait", "db-instance-deleted", "--db-instance-identifier", name)
    if instances(aws, env):
        raise ValueError("RDS 삭제 완료를 확인하지 못했습니다.")


def check_restore_plan(plan, archived, missing):
    if plan.get("errored") is not False or plan.get("deferred_changes"):
        raise ValueError("RDS 복구 계획에 오류 또는 보류 항목이 있습니다.")
    expected = {DATABASES[key][1]: key for key in missing}
    created = set()
    for item in plan["resource_changes"]:
        change = item["change"]
        actions = change["actions"]
        if actions in (["no-op"], ["read"]):
            continue
        address = item["address"]
        key = expected.get(address)
        after = change["after"]
        if not (
            key and actions == ["create"] and after["identifier"] == DATABASES[key][0]
            and after["snapshot_identifier"] == archived[key]["snapshot"]
            and after["publicly_accessible"] is False and after["deletion_protection"] is True
            and after["manage_master_user_password"] is True and after["storage_encrypted"] is True
        ):
            raise ValueError(f"RDS 복구 외 변경을 발견했습니다: {address} {actions}")
        created.add(key)
    if created != missing:
        raise ValueError("사라진 Sky RDS 전부에 대해 스냅샷 기반 복구 계획이 필요합니다.")


def restore_archived(aws, terraform, env, root, directory, account, region, *, dry_run=False):
    archived = read_archive(root, account, region)
    if archived is None:
        return False
    found = instances(aws, env)
    missing = set()
    for key, (name, _) in DATABASES.items():
        record = archived[key]
        verify_snapshot(
            aws, env, account=account, region=region, name=name,
            snapshot_id=record["snapshot"], source_id=record["source_id"],
        )
        if name not in found:
            missing.add(key)
        elif found[name]["DbiResourceId"] == record["source_id"]:
            raise ValueError(f"{name}: original database still exists, finish the archive before resume")
    if missing:
        plan_file = Path(directory) / "database-restore.tfplan"
        snapshots = json.dumps({key: record["snapshot"] for key, record in archived.items()})
        terraform(
            env, "plan", "-input=false", "-no-color", "-lock-timeout=30s",
            "-var=sky_db_archive_frozen=false", f"-var=sky_db_restore_snapshots={snapshots}",
            *(f"-target={DATABASES[key][1]}" for key in sorted(missing)),
            f"-out={plan_file}", capture=True,
        )
        plan = json.loads(terraform(env, "show", "-json", str(plan_file), capture=True))
        check_restore_plan(plan, archived, missing)
        print("Sky RDS 스냅샷 복구 계획 검증 완료.", flush=True)
        if not dry_run:
            terraform(env, "apply", "-input=false", "-no-color", "-lock-timeout=30s", str(plan_file), capture=True)
    if dry_run:
        return True
    for name, _ in DATABASES.values():
        aws(env, "rds", "wait", "db-instance-available", "--db-instance-identifier", name)
    for attempt in range(12):
        restored = instances(aws, env)
        if all(controlled_instance(restored[name]) for name, _ in DATABASES.values()):
            break
        if attempt == 11:
            raise ValueError("복원된 DB의 삭제 보호와 관리 자격증명을 확인하지 못했습니다.")
        time.sleep(5)
    for key, (name, _) in DATABASES.items():
        if instance_binding(restored[name]) != archived[key]["binding"]:
            raise ValueError(f"{name}: 복구 DB의 주소 또는 네트워크 검증에 실패했습니다. ECS는 중지 상태입니다.")
    _, control = archive_paths(root)
    write_json(root, control, {"sky_db_archive_frozen": False})
    print("Sky RDS 두 대의 스냅샷 복원과 기존 접속 설정 확인 완료.", flush=True)
    return True
