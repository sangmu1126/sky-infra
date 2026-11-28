import unittest
from unittest.mock import Mock

from sky_database_archive import DATABASES, check_restore_plan, verify_snapshot


class DatabaseArchiveTests(unittest.TestCase):
    def setUp(self):
        self.name, self.address = DATABASES["state"]
        self.snapshot = self.name + "-archive-20261129"
        self.archive = {"state": {"snapshot": self.snapshot}}

    def check(self, **replacement):
        after = {
            "identifier": self.name,
            "snapshot_identifier": self.snapshot,
            "publicly_accessible": False,
            "deletion_protection": True,
            "manage_master_user_password": True,
            "storage_encrypted": True,
        }
        check_restore_plan({
            "errored": False,
            "resource_changes": [{
                "address": self.address,
                "change": {"actions": ["create"], "after": {**after, **replacement}},
            }],
        }, self.archive, {"state"})

    def test_restore_must_be_private_and_use_the_exact_snapshot(self):
        self.check()
        for replacement in ({"snapshot_identifier": None}, {"publicly_accessible": True}):
            with self.subTest(replacement=replacement), self.assertRaises(ValueError):
                self.check(**replacement)

    def test_archive_requires_verified_source_and_available_encrypted_manual_snapshot(self):
        account, region = "123456789012", "ap-northeast-2"
        record = {
            "DBSnapshotArn": f"arn:aws:rds:{region}:{account}:snapshot:{self.snapshot}",
            "DBInstanceIdentifier": self.name,
            "DbiResourceId": "source-db",
            "SnapshotType": "manual",
            "Status": "available",
            "Encrypted": True,
            "TagList": [{"Key": "sky:purpose", "Value": "personal-runtime-archive"}],
        }
        for status in ("available", "creating"):
            aws = Mock(return_value={"DBSnapshots": [{**record, "Status": status}]})
            options = dict(account=account, region=region, name=self.name,
                           snapshot_id=self.snapshot, source_id="source-db")
            if status == "available":
                self.assertEqual(verify_snapshot(aws, {}, **options), record)
            else:
                with self.assertRaises(ValueError):
                    verify_snapshot(aws, {}, **options)
