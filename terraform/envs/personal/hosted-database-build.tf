# Explicit trusted-owner opt-in. Neither API nor uploaded build code receives pool credentials.
variable "hosted_database_build" {
  type    = object({ policy_json = string })
  default = null
  validation {
    condition = var.hosted_database_build == null || try(
      var.enable_scoped_deployments && var.enable_shared_workload_pool &&
      jsondecode(var.hosted_database_build.policy_json).version == 1 &&
      jsondecode(var.hosted_database_build.policy_json).account_id == var.aws_account_id &&
      jsondecode(var.hosted_database_build.policy_json).region == var.region &&
      jsondecode(var.hosted_database_build.policy_json).organization_id == "personal" &&
      jsondecode(var.hosted_database_build.policy_json).pool_id == "personal" &&
      jsondecode(var.hosted_database_build.policy_json).instance_id == "${var.name_prefix}-workload-pool" &&
      length(jsondecode(var.hosted_database_build.policy_json).allowed_users) > 0 &&
      length(jsondecode(var.hosted_database_build.policy_json).allowed_users) <= 32 &&
    timecmp(jsondecode(var.hosted_database_build.policy_json).expires_at, jsondecode(var.security_effect_budget_json).expires_at) <= 0, false)
    error_message = "Trusted DB builds need scoped deployment, existing personal pool, explicit users and an expiry within the original quota approval."
  }
}
locals {
  database_build_enabled         = var.hosted_database_build != null
  database_build_api_environment = local.database_build_enabled ? { SKY_DATABASE_BUILD_POLICY_JSON = var.hosted_database_build.policy_json } : {}
  database_build_worker_environment = local.database_build_enabled ? merge(local.database_build_api_environment, {
    SKY_SHARED_DATABASE_POOL_JSON = jsonencode(module.workload_pool[0].registration)
    SKY_DATABASE_BUILD_EXECUTION_JSON = jsonencode({
      security_group = module.workload_pool[0].runtime_security_group_id
      subnets        = [for subnet in aws_subnet.workload_application : subnet.id]
      boundary_arn   = aws_iam_policy.workload_execution_boundary[0].arn
    })
    TMPDIR = "/scratch/work"
  }) : {}
  pool_secret_resource = var.enable_shared_workload_pool ? "arn:aws:secretsmanager:${var.region}:${var.aws_account_id}:secret:sky-pool/personal/*" : ""
}
resource "aws_iam_policy" "workload_execution_boundary" {
  count = local.database_build_enabled ? 1 : 0
  name  = "${var.name_prefix}-workload-execution-boundary"
  policy = jsonencode({ Version = "2012-10-17", Statement = [
    { Effect = "Allow", Action = ["ecr:GetAuthorizationToken"], Resource = "*" },
    { Effect = "Allow", Action = ["ecr:BatchCheckLayerAvailability", "ecr:GetDownloadUrlForLayer", "ecr:BatchGetImage"], Resource = "arn:aws:ecr:${var.region}:${var.aws_account_id}:repository/sky-managed" },
    { Effect = "Allow", Action = ["logs:CreateLogStream", "logs:PutLogEvents"], Resource = "arn:aws:logs:${var.region}:${var.aws_account_id}:log-group:/sky/workloads/$${aws:PrincipalTag/sky-organization}/$${aws:PrincipalTag/sky-application}/$${aws:PrincipalTag/sky-job}:log-stream:app/*" },
    { Effect = "Allow", Action = ["secretsmanager:GetSecretValue"], Resource = local.pool_secret_resource, Condition = { StringEquals = { "secretsmanager:ResourceTag/sky-organization-id" = "$${aws:PrincipalTag/sky-organization}", "secretsmanager:ResourceTag/sky-application-id" = "$${aws:PrincipalTag/sky-application}", "secretsmanager:ResourceTag/sky-pool-id" = "personal" } } },
    { Effect = "Allow", Action = ["kms:Decrypt"], Resource = module.workload_pool[0].registration.settings.app_secret_kms_arn, Condition = { StringEquals = { "kms:ViaService" = "secretsmanager.${var.region}.amazonaws.com" }, StringLike = { "kms:EncryptionContext:SecretARN" = local.pool_secret_resource } } }
  ] })
  tags = { app = "sky", "sky:purpose" = "workload-execution-boundary" }
}
resource "aws_iam_role_policy" "build_database_preparation" {
  count = local.database_build_enabled ? 1 : 0
  role  = aws_iam_role.build_worker[0].id
  policy = jsonencode({ Version = "2012-10-17", Statement = [
    { Sid = "SeparateImmutableDatabaseReceipts", Effect = "Allow", Action = ["s3:GetObject", "s3:PutObject"], Resource = "${module.artifacts.bucket_arn}/database-preparations/personal/*/*.json", Condition = { StringEquals = { "s3:ResourceAccount" = var.aws_account_id } } },
    { Sid = "AuditRegisteredPool", Effect = "Allow", Action = ["rds:DescribeDBInstances", "rds:ListTagsForResource"], Resource = "arn:aws:rds:${var.region}:${var.aws_account_id}:db:${module.workload_pool[0].identifier}" },
    { Effect = "Allow", Action = ["ec2:DescribeSecurityGroups", "ec2:DescribeSubnets"], Resource = "*" },
    { Sid = "ReadOnlyRegisteredPoolAdministrator", Effect = "Allow", Action = ["secretsmanager:GetSecretValue", "secretsmanager:DescribeSecret"], Resource = module.workload_pool[0].registration.settings.admin_secret_arn },
    { Sid = "CreateTaggedApplicationSecret", Effect = "Allow", Action = ["secretsmanager:CreateSecret", "secretsmanager:TagResource"], Resource = local.pool_secret_resource, Condition = { StringEquals = { "aws:RequestTag/sky-managed" = "true", "aws:RequestTag/sky-database-role" = "shared_workload", "aws:RequestTag/sky-pool-id" = "personal", "aws:RequestTag/sky-organization-id" = "personal" }, Null = { "aws:RequestTag/sky-application-id" = "false", "aws:RequestTag/sky-allocation-id" = "false" } } },
    { Effect = "Allow", Action = ["secretsmanager:DescribeSecret", "secretsmanager:GetSecretValue", "secretsmanager:GetResourcePolicy", "secretsmanager:PutResourcePolicy"], Resource = local.pool_secret_resource, Condition = { StringEquals = { "secretsmanager:ResourceTag/sky-managed" = "true", "secretsmanager:ResourceTag/sky-pool-id" = "personal", "secretsmanager:ResourceTag/sky-organization-id" = "personal" } } },
    { Effect = "Allow", Action = ["kms:GenerateDataKey", "kms:Decrypt"], Resource = module.workload_pool[0].registration.settings.app_secret_kms_arn, Condition = { StringEquals = { "kms:ViaService" = "secretsmanager.${var.region}.amazonaws.com" }, StringLike = { "kms:EncryptionContext:SecretARN" = local.pool_secret_resource } } },
    { Sid = "CreateOnlyBoundedExecutionRoles", Effect = "Allow", Action = ["iam:CreateRole"], Resource = "arn:aws:iam::${var.aws_account_id}:role/sky-workload-*", Condition = { StringEquals = { "iam:PermissionsBoundary" = aws_iam_policy.workload_execution_boundary[0].arn, "aws:RequestTag/sky-managed" = "true", "aws:RequestTag/sky-organization" = "personal" }, Null = { "aws:RequestTag/sky-job" = "false", "aws:RequestTag/sky-application" = "false" } } },
    { Effect = "Allow", Action = ["iam:TagRole"], Resource = "arn:aws:iam::${var.aws_account_id}:role/sky-workload-*", Condition = { StringEquals = { "aws:RequestTag/sky-managed" = "true", "aws:RequestTag/sky-organization" = "personal" }, Null = { "aws:RequestTag/sky-job" = "false", "aws:RequestTag/sky-application" = "false" } } },
    { Effect = "Allow", Action = ["iam:GetRole", "iam:ListRolePolicies", "iam:ListAttachedRolePolicies", "iam:GetRolePolicy"], Resource = "arn:aws:iam::${var.aws_account_id}:role/sky-workload-*" },
    { Sid = "PolicyOnlyWithinMandatoryBoundary", Effect = "Allow", Action = ["iam:PutRolePolicy"], Resource = "arn:aws:iam::${var.aws_account_id}:role/sky-workload-*", Condition = { StringEquals = { "iam:ResourceTag/sky-managed" = "true", "iam:ResourceTag/sky-organization" = "personal", "iam:PermissionsBoundary" = aws_iam_policy.workload_execution_boundary[0].arn } } },
    { Effect = "Allow", Action = ["logs:CreateLogGroup", "logs:TagResource", "logs:TagLogGroup", "logs:PutRetentionPolicy", "logs:ListTagsLogGroup"], Resource = "arn:aws:logs:${var.region}:${var.aws_account_id}:log-group:/sky/workloads/personal/*" },
    { Effect = "Allow", Action = ["logs:DescribeLogGroups"], Resource = "*" }
  ] })
}
# SQL and source extraction use bounded ephemeral scratch, never a Docker socket.

resource "aws_subnet" "workload_application" {
  for_each                = local.database_build_enabled ? { "ap-northeast-2a" = "10.42.20.0/24", "ap-northeast-2c" = "10.42.21.0/24" } : {}
  vpc_id                  = aws_vpc.this.id
  availability_zone       = each.key
  cidr_block              = each.value
  map_public_ip_on_launch = true
  tags                    = { Name = "${var.name_prefix}-application-${each.key}", "sky:tier" = "workload" }
}
resource "aws_route_table_association" "workload_application" {
  for_each       = aws_subnet.workload_application
  subnet_id      = each.value.id
  route_table_id = aws_route_table.bridge[0].id
}
