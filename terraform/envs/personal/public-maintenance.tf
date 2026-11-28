resource "aws_s3_bucket" "api_maintenance" {
  count         = local.maintenance_page_present ? 1 : 0
  bucket_prefix = "sky-api-maintenance-"
}

resource "aws_s3_bucket_public_access_block" "api_maintenance" {
  count                   = local.maintenance_page_present ? 1 : 0
  bucket                  = aws_s3_bucket.api_maintenance[0].id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_object" "api_maintenance" {
  count         = local.maintenance_page_present ? 1 : 0
  bucket        = aws_s3_bucket.api_maintenance[0].id
  key           = "index.html"
  content       = "<!doctype html><html lang=\"ko\"><meta charset=\"utf-8\"><title>Sky 점검 중</title><h1>Sky 점검 중</h1><p>서비스가 일시 중지되어 있습니다.</p></html>"
  content_type  = "text/html; charset=utf-8"
  cache_control = "no-store"
}

resource "aws_cloudfront_origin_access_control" "api_maintenance" {
  count                             = local.maintenance_page_present ? 1 : 0
  name                              = "${var.name_prefix}-maintenance"
  origin_access_control_origin_type = "s3"
  signing_behavior                  = "always"
  signing_protocol                  = "sigv4"
}

resource "aws_s3_bucket_policy" "api_maintenance" {
  count  = local.maintenance_page_present ? 1 : 0
  bucket = aws_s3_bucket.api_maintenance[0].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "cloudfront.amazonaws.com" }
      Action    = "s3:GetObject"
      Resource  = "${aws_s3_bucket.api_maintenance[0].arn}/index.html"
      Condition = { StringEquals = { "AWS:SourceArn" = aws_cloudfront_distribution.api[0].arn } }
    }]
  })
  depends_on = [aws_s3_bucket_public_access_block.api_maintenance]
}
