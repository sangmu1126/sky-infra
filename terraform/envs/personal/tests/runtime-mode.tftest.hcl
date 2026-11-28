mock_provider "aws" {
  mock_resource "aws_lb" {
    defaults = { arn = "arn:aws:elasticloadbalancing:ap-northeast-2:123456789012:loadbalancer/app/sky-api/0123456789abcdef", dns_name = "internal-sky.ap-northeast-2.elb.amazonaws.com" }
  }
  mock_resource "aws_lb_target_group" {
    defaults = { arn = "arn:aws:elasticloadbalancing:ap-northeast-2:123456789012:targetgroup/sky-api/0123456789abcdef" }
  }
  mock_resource "aws_cloudfront_distribution" {
    defaults = { domain_name = "personal.cloudfront.net", arn = "arn:aws:cloudfront::123456789012:distribution/TEST" }
  }
  mock_resource "aws_cognito_user_pool" {
    defaults = { id = "ap-northeast-2_TestPool", endpoint = "cognito-idp.ap-northeast-2.amazonaws.com/ap-northeast-2_TestPool" }
  }
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::123456789012:role/mock-runtime" }
  }
  mock_data "aws_caller_identity" {
    defaults = { account_id = "123456789012" }
  }
  mock_data "aws_region" {
    defaults = { region = "ap-northeast-2" }
  }
}

variables {
  aws_account_id                = "123456789012"
  enable_api_role               = true
  enable_public_api             = true
  enable_outbox_service         = true
  enable_ssm_bridge             = true
  enable_shared_workload_pool   = false
  enable_builder_role           = false
  enable_build_worker_role      = false
  enable_build_worker_preflight = false
  ssm_bridge_ami_id             = "ami-0123456789abcdef0"
  outbox_service_image          = "123456789012.dkr.ecr.ap-northeast-2.amazonaws.com/sky-platform@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
  public_api_image              = "123456789012.dkr.ecr.ap-northeast-2.amazonaws.com/sky-platform@sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
  sky_keep_maintenance_page     = true
}

run "maintenance_detaches_edge_before_removal" {
  command = apply
  variables {
    sky_runtime_mode = "maintenance"
  }
  assert {
    condition     = length(aws_lb.api) == 1 && length(aws_cloudfront_vpc_origin.api) == 1 && one(aws_cloudfront_distribution.api[0].origin).origin_id == "maintenance"
    error_message = "The distribution must detach from the VPC origin before edge removal."
  }
  assert {
    condition     = aws_s3_bucket_public_access_block.api_maintenance[0].block_public_policy && aws_ecs_service.public_api[0].desired_count == 0 && aws_ecs_service.outbox[0].desired_count == 0
    error_message = "Maintenance keeps the page private and both ECS services at zero."
  }
}

run "parked_preserves_distribution_identity" {
  command = apply
  variables {
    sky_runtime_mode = "parked"
  }
  assert {
    condition     = length(aws_lb.api) == 0 && length(aws_lb_listener.api) == 0 && length(aws_cloudfront_vpc_origin.api) == 0 && length(aws_lb_target_group.api) == 1 && aws_ecs_service.public_api[0].desired_count == 0
    error_message = "Parked mode removes the billable edge while preserving the ECS service and its target group."
  }
  assert {
    condition     = output.public_api.origin == run.maintenance_detaches_edge_before_removal.public_api.origin && output.public_api.distribution_id == run.maintenance_detaches_edge_before_removal.public_api.distribution_id && output.public_api.user_pool_id == run.maintenance_detaches_edge_before_removal.public_api.user_pool_id && output.public_api.client_id == run.maintenance_detaches_edge_before_removal.public_api.client_id
    error_message = "Parking must preserve the HTTPS URL and Cognito identity."
  }
}

run "restore_returns_to_original_origin" {
  command = apply
  variables {
    sky_runtime_mode = "active"
  }
  assert {
    condition     = length(aws_lb.api) == 1 && length(aws_cloudfront_vpc_origin.api) == 1 && one(aws_cloudfront_distribution.api[0].origin).origin_id == "private-api" && aws_ecs_service.public_api[0].desired_count == 1 && aws_ecs_service.outbox[0].desired_count == 1
    error_message = "Recovery must restore the original API route and both services."
  }
  assert {
    condition     = output.public_api.distribution_id == run.parked_preserves_distribution_identity.public_api.distribution_id && output.public_api.client_id == run.parked_preserves_distribution_identity.public_api.client_id
    error_message = "Recovery must retain the existing distribution and Cognito client."
  }
}

run "archived_databases_reject_plain_apply" {
  command = plan
  module {
    source = "../../modules/state-db"
  }
  variables {
    name_prefix       = "sky-personal"
    data_subnet_ids   = ["subnet-11111111", "subnet-22222222"]
    security_group_id = "sg-11111111"
    archive_frozen    = true
  }
  expect_failures = [aws_db_instance.this]
}

run "state_database_restore_uses_snapshot" {
  command = plan
  module {
    source = "../../modules/state-db"
  }
  variables {
    name_prefix         = "sky-personal"
    data_subnet_ids     = ["subnet-11111111", "subnet-22222222"]
    security_group_id   = "sg-11111111"
    instance_class      = "db.t4g.micro"
    multi_az            = false
    restore_snapshot_id = "sky-personal-state-archive-20261129"
  }
  assert {
    condition     = aws_db_instance.this.snapshot_identifier == var.restore_snapshot_id && aws_db_instance.this.deletion_protection && aws_db_instance.this.manage_master_user_password && !aws_db_instance.this.publicly_accessible
    error_message = "Recovery must use the pinned snapshot with private access and deletion protection."
  }
}

run "workload_database_restore_uses_snapshot" {
  command = plan
  module {
    source = "../../modules/workload-pool"
  }
  variables {
    name_prefix                 = "sky-personal"
    vpc_id                      = "vpc-11111111"
    data_subnet_ids             = ["subnet-11111111", "subnet-22222222"]
    allocator_security_group_id = "sg-11111111"
    instance_class              = "db.t4g.micro"
    pool_id                     = "personal"
    restore_snapshot_id         = "sky-personal-workload-pool-archive-20261129"
  }
  assert {
    condition     = aws_db_instance.this.snapshot_identifier == var.restore_snapshot_id && aws_db_instance.this.deletion_protection && aws_db_instance.this.manage_master_user_password && !aws_db_instance.this.publicly_accessible
    error_message = "Recovery must use the pinned workload snapshot with private access and deletion protection."
  }
}
