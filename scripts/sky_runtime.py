"""Pause or resume the personal Seoul Sky environment with a checked Terraform plan."""

import argparse
import json
import os
import re
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

from sky_database_archive import read_archive, remove_archived, restore_archived


ACCOUNT = "265233844540"
REGION = "ap-northeast-2"
ROOT = Path(__file__).resolve().parents[1] / "terraform" / "envs" / "personal"
MODE_FILE = ROOT / "sky-runtime.auto.tfvars.json"
DATABASES = ("sky-personal-state", "sky-personal-workload-pool")
BRIDGE = "i-00b8bcbda73f15616"
SERVICES = ("sky-personal-api", "sky-personal-outbox")
EDGE = {
    "aws_lb.api[0]",
    "aws_lb_listener.api[0]",
    "aws_cloudfront_vpc_origin.api[0]",
    "aws_vpc_security_group_ingress_rule.api_from_cloudfront[0]",
}
MAINTENANCE = {
    "aws_s3_bucket.api_maintenance[0]",
    "aws_s3_bucket_policy.api_maintenance[0]",
    "aws_s3_bucket_public_access_block.api_maintenance[0]",
    "aws_s3_object.api_maintenance[0]",
    "aws_cloudfront_origin_access_control.api_maintenance[0]",
}
DISTRIBUTION = "aws_cloudfront_distribution.api[0]"


def check_plan(plan, mode):
    if plan.get("errored") is not False or plan.get("deferred_changes"):
        raise ValueError("Terraform 계획에 오류 또는 보류된 변경이 있습니다.")
    for resource in plan["resource_changes"]:
        address = resource["address"]
        change = resource["change"]
        actions = change["actions"]
        if actions in (["no-op"], ["read"]):
            continue
        allowed = (
            (address in EDGE and actions == (["delete"] if mode == "parked" else ["create"]))
            or (address in MAINTENANCE and actions == ["create"])
            or (address == DISTRIBUTION and actions == ["update"] and mode != "parked")
        )
        if not allowed:
            raise ValueError(f"Sky 전환 범위 밖 변경을 발견했습니다: {address} {actions}")


def verify_identity(api, outbox):
    if (
        api["service_name"] != SERVICES[0]
        or outbox["service_name"] != SERVICES[1]
        or api["cluster_arn"] != f"arn:aws:ecs:{REGION}:{ACCOUNT}:cluster/sky-personal-outbox"
        or not re.fullmatch(r"https://[a-z0-9]+\.cloudfront\.net", api["origin"])
    ):
        raise ValueError("개인 Sky 서비스와 고정 CloudFront 주소를 확인할 수 없습니다.")
    return api["origin"]


def terraform(env, *args, capture=False):
    return subprocess.run(
        ["terraform", f"-chdir={ROOT}", *args], env=env, check=True, text=True, capture_output=capture
    ).stdout


def aws(env, *args):
    output = subprocess.check_output(
        ["aws", "--region", REGION, "--no-cli-pager", "--output", "json", *args], env=env, text=True
    )
    return json.loads(output) if output.strip() else None


def wait_for_page(origin, maintenance):
    path = "/" if maintenance else "/ready"
    for _ in range(30):
        try:
            with urllib.request.urlopen(origin + path, timeout=10) as response:
                if response.status == 200 and response.geturl() == origin + path and (
                    not maintenance or "Sky 점검 중".encode() in response.read(8192)
                ):
                    return
        except OSError:
            pass
        time.sleep(10)
    raise ValueError(f"CloudFront에서 예상 응답을 확인하지 못했습니다: {origin}{path}")


def verify_services(env, desired):
    aws(env, "ecs", "wait", "services-stable", "--cluster", "sky-personal-outbox", "--services", *SERVICES)
    services = aws(
        env, "ecs", "describe-services", "--cluster", "sky-personal-outbox", "--services", *SERVICES
    )["services"]
    if {item["serviceName"] for item in services} != set(SERVICES) or any(
        item["desiredCount"] != desired or item["runningCount"] != desired or item["pendingCount"]
        for item in services
    ):
        raise ValueError("Sky API·outbox 태스크 수가 요청과 다릅니다.")


def scale_services(env, desired):
    services = aws(
        env, "ecs", "describe-services", "--cluster", "sky-personal-outbox", "--services", *SERVICES
    )["services"]
    if {item["serviceName"] for item in services} != set(SERVICES) or any(
        item["status"] != "ACTIVE" for item in services
    ):
        raise ValueError("개인 Sky ECS 서비스 두 개를 확인하지 못했습니다.")
    for item in services:
        if item["desiredCount"] != desired:
            aws(
                env, "ecs", "update-service", "--cluster", "sky-personal-outbox",
                "--service", item["serviceName"], "--desired-count", str(desired),
            )
    verify_services(env, desired)


def db_status(env, identifier):
    instances = aws(env, "rds", "describe-db-instances", "--db-instance-identifier", identifier)["DBInstances"]
    return instances[0]["DBInstanceStatus"]


def power_databases(env, active):
    ready, waiting = ("available", "starting") if active else ("stopped", "stopping")
    action = "start" if active else "stop"
    observed = {identifier: db_status(env, identifier) for identifier in DATABASES}
    for identifier, status in observed.items():
        if status == ("stopping" if active else "starting"):
            observed[identifier] = await_db(env, identifier, "stopped" if active else "available")
    if any(status not in {ready, waiting, "stopped" if active else "available"} for status in observed.values()):
        raise ValueError(f"DB 상태 전환을 시작할 수 없습니다: {observed}")
    for identifier, status in observed.items():
        if status not in {ready, waiting}:
            aws(env, "rds", f"{action}-db-instance", "--db-instance-identifier", identifier)
    for identifier in DATABASES:
        await_db(env, identifier, ready)


def await_db(env, identifier, expected):
    for _ in range(60):
        if db_status(env, identifier) == expected:
            return expected
        time.sleep(15)
    raise ValueError(f"{identifier} 상태가 {expected}에 도달하지 않았습니다.")


def power_bridge(env, active):
    instance = aws(env, "ec2", "describe-instances", "--instance-ids", BRIDGE)["Reservations"][0]["Instances"][0]
    if {"Key": "Name", "Value": "sky-personal-ssm"} not in instance["Tags"]:
        raise ValueError("개인 Sky 관리 EC2 식별 실패")
    state = instance["State"]["Name"]
    expected = "running" if active else "stopped"
    if active and state == "stopping":
        aws(env, "ec2", "wait", "instance-stopped", "--instance-ids", BRIDGE)
        state = "stopped"
    if state in {"running", "stopped", "pending"} and state != expected:
        if not (active and state == "pending"):
            aws(env, "ec2", "start-instances" if active else "stop-instances", "--instance-ids", BRIDGE)
    aws(env, "ec2", "wait", f"instance-{expected}", "--instance-ids", BRIDGE)


def apply_mode(env, mode, directory, *, dry_run=False, before_apply=None):
    plan_file = Path(directory) / "runtime.tfplan"
    api = json.loads(terraform(env, "output", "-json", "public_api", capture=True))
    outbox = json.loads(terraform(env, "output", "-json", "outbox_service", capture=True))
    origin = verify_identity(api, outbox)
    # This stack also contains independently operated build and security services.
    selected = sorted(EDGE | MAINTENANCE | {DISTRIBUTION})
    terraform(
        env, "plan", "-input=false", "-no-color", "-compact-warnings", "-lock-timeout=30s",
        f"-var=sky_runtime_mode={mode}", "-var=sky_keep_maintenance_page=true",
        *(f"-target={address}" for address in selected),
        f"-out={plan_file}", capture=True,
    )
    check_plan(json.loads(terraform(env, "show", "-json", str(plan_file), capture=True)), mode)
    print(f"Sky {mode} 계획 확인 완료", flush=True)
    if dry_run:
        return origin
    if before_apply:
        before_apply()
    with tempfile.NamedTemporaryFile(mode="w", dir=ROOT, prefix=".sky-runtime-", delete=False) as mode_file:
        json.dump({"sky_runtime_mode": mode, "sky_keep_maintenance_page": True}, mode_file)
    os.replace(mode_file.name, MODE_FILE)
    terraform(env, "apply", "-input=false", "-no-color", "-lock-timeout=30s", str(plan_file))
    return origin


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=("pause", "resume", "check", "archive-databases", "check-archive-restore"))
    cli.add_argument("--profile", default="default")
    cli.add_argument("--mode", choices=("active", "maintenance", "parked"), default="maintenance",
                     help="Terraform mode to validate with check")
    cli.add_argument("--archive-date", help="YYYYMMDD suffix of both verified manual RDS snapshots")
    args = cli.parse_args()
    if args.action == "archive-databases" and not re.fullmatch(r"[0-9]{8}", args.archive_date or ""):
        cli.error("archive-databases requires --archive-date YYYYMMDD")
    env = {
        key: value for key, value in os.environ.items()
        if not key.startswith(("TF_CLI_ARGS", "AWS_ENDPOINT_URL"))
    }
    env.update(AWS_PROFILE=args.profile, AWS_REGION=REGION)
    if aws(env, "sts", "get-caller-identity")["Account"] != ACCOUNT:
        cli.error("개인 Sky AWS 계정이 아닙니다.")
    with tempfile.TemporaryDirectory(prefix="sky-runtime-") as directory:
        if args.action == "check":
            apply_mode(env, args.mode, directory, dry_run=True)
        elif args.action == "check-archive-restore":
            if not restore_archived(aws, terraform, env, ROOT, directory, ACCOUNT, REGION, dry_run=True):
                cli.error("Personal Sky DB archive is not active.")
        elif args.action == "archive-databases":
            mode = json.loads(MODE_FILE.read_text()).get("sky_runtime_mode")
            if mode != "parked":
                cli.error("Sky must be parked before archiving its RDS instances.")
            clusters = aws(env, "ecs", "describe-clusters", "--clusters", "default", "sky-personal-outbox")
            if clusters["failures"] or len(clusters["clusters"]) != 2 or any(
                cluster["runningTasksCount"] or cluster["pendingTasksCount"]
                for cluster in clusters["clusters"]
            ):
                cli.error("Sky ECS tasks must be stopped before archiving.")
            verify_services(env, 0)
            remove_archived(aws, env, ROOT, ACCOUNT, REGION, args.archive_date)
            print("Sky RDS 두 대가 삭제됐습니다. 스냅샷 복원 경로가 보존됐습니다.", flush=True)
        elif args.action == "pause":
            saved = json.loads(MODE_FILE.read_text()) if MODE_FILE.exists() else {}
            mode = "parked" if saved.get("sky_runtime_mode") == "parked" else "maintenance"
            origin = apply_mode(env, mode, directory, before_apply=lambda: scale_services(env, 0))
            wait_for_page(origin, maintenance=True)
            if mode == "maintenance":
                apply_mode(env, "parked", directory)
            if read_archive(ROOT, ACCOUNT, REGION) is None:
                power_databases(env, active=False)
            power_bridge(env, active=False)
            print("Sky 중지 및 점검 페이지 확인 완료.", flush=True)
        else:
            def start_dependencies():
                if not restore_archived(aws, terraform, env, ROOT, directory, ACCOUNT, REGION):
                    power_databases(env, active=True)
                power_bridge(env, active=True)

            # Restoring RDS changes the remote state. Replan the edge afterwards.
            apply_mode(env, "active", directory, dry_run=True)
            start_dependencies()
            origin = apply_mode(env, "active", directory)
            scale_services(env, 1)
            wait_for_page(origin, maintenance=False)
            print(f"Sky 복구 확인 완료: {origin}/ready", flush=True)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        # Saved plan output can include infrastructure details or credentials.
        raise SystemExit(f"{error.cmd[0]} {error.returncode}: Sky 전환 명령이 중단됐습니다.") from None
    except (ValueError, KeyError, OSError) as error:
        raise SystemExit(str(error)) from None
