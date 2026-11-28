import unittest

from sky_runtime import ACCOUNT, DISTRIBUTION, REGION, check_plan, verify_identity


class TestRuntimePlan(unittest.TestCase):
    def plan(self, address, actions, before=None, after=None):
        return {
            "errored": False,
            "complete": False,
            "resource_changes": [{
                "address": address,
                "change": {"actions": actions, "before": before, "after": after},
            }],
            "planned_values": {"outputs": {
                "public_api": {"value": {
                    "service_name": "sky-personal-api",
                    "origin": "https://personal.cloudfront.net",
                    "cluster_arn": f"arn:aws:ecs:{REGION}:{ACCOUNT}:cluster/sky-personal-outbox",
                }},
                "outbox_service": {"value": {"service_name": "sky-personal-outbox"}},
            }},
        }

    def test_only_parked_plan_can_delete_the_edge(self):
        plan = self.plan("aws_lb.api[0]", ["delete"])
        check_plan(plan, "parked")
        with self.assertRaises(ValueError):
            check_plan(plan, "maintenance")

    def test_cloudfront_replacement_and_database_deletion_are_rejected(self):
        for address, actions in (
            (DISTRIBUTION, ["delete", "create"]),
            ("module.state_db.aws_db_instance.this", ["delete"]),
            ('aws_ecs_service.security_observer["worker"]', ["update"]),
        ):
            with self.subTest(address=address), self.assertRaises(ValueError):
                check_plan(self.plan(address, actions), "parked")

    def test_ecs_changes_are_excluded_from_terraform_apply(self):
        with self.assertRaises(ValueError):
            check_plan(self.plan("aws_ecs_service.outbox[0]", ["update"]), "active")

    def test_scope_uses_existing_state_outputs(self):
        outputs = self.plan("aws_lb.api[0]", ["no-op"])["planned_values"]["outputs"]
        api, outbox = (outputs[key]["value"] for key in ("public_api", "outbox_service"))
        self.assertEqual(verify_identity(api, outbox), api["origin"])
        with self.assertRaises(ValueError):
            verify_identity({**api, "origin": "https://unrelated.example"}, outbox)


if __name__ == "__main__":
    unittest.main()
