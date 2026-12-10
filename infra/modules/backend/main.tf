locals {
  name_prefix      = "${var.project_name}-${var.environment}"
  consulta_fn_name = "${local.name_prefix}-consulta"
  reporte_fn_name  = "${local.name_prefix}-reporte"
  fixture_files    = fileset("${var.project_root}/fixtures", "*.json")

  base_env_vars = merge(
    {
      ENVIRONMENT         = var.environment
      S3_BUCKET           = aws_s3_bucket.data.bucket
      DDB_TABLE           = aws_dynamodb_table.results.name
      TENANT_MAP_JSON     = jsonencode(var.tenant_map)
      ALLOW_TENANT_HEADER = var.allow_tenant_header ? "true" : "false"
    },
    var.lambda_aws_endpoint_url != "" ? {
      AWS_ENDPOINT_URL = var.lambda_aws_endpoint_url
    } : {}
  )
}

# -----------------------------------------------------------------------------
# Storage: Private S3 Bucket & DynamoDB Table
# -----------------------------------------------------------------------------

resource "aws_s3_bucket" "data" {
  bucket        = var.bucket_name
  force_destroy = var.s3_force_destroy
}

resource "aws_s3_bucket_public_access_block" "data" {
  bucket = aws_s3_bucket.data.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "data" {
  bucket = aws_s3_bucket.data.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_dynamodb_table" "results" {
  name         = var.ddb_table_name
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "PK"
  range_key    = "SK"

  attribute {
    name = "PK"
    type = "S"
  }

  attribute {
    name = "SK"
    type = "S"
  }

  ttl {
    attribute_name = "ttl"
    enabled        = true
  }
}

# -----------------------------------------------------------------------------
# CloudWatch Log Groups (explicit ARNs to avoid wildcard IAM resources)
# -----------------------------------------------------------------------------

resource "aws_cloudwatch_log_group" "consulta" {
  name              = "/aws/lambda/${local.consulta_fn_name}"
  retention_in_days = 7
}

resource "aws_cloudwatch_log_group" "reporte" {
  name              = "/aws/lambda/${local.reporte_fn_name}"
  retention_in_days = 7
}

# -----------------------------------------------------------------------------
# IAM Roles & Least-Privilege Policies (no Action:* or Resource:*)
# -----------------------------------------------------------------------------

data "aws_iam_policy_document" "lambda_assume_role" {
  statement {
    effect  = "Allow"
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "lambda_consulta" {
  name               = "${local.consulta_fn_name}-role"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

data "aws_iam_policy_document" "lambda_consulta" {
  statement {
    sid       = "AllowPutRawS3"
    effect    = "Allow"
    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.data.arn}/raw/*"]
  }

  statement {
    sid       = "AllowPutAndGetCacheDynamoDB"
    effect    = "Allow"
    actions   = ["dynamodb:GetItem", "dynamodb:PutItem"]
    resources = [aws_dynamodb_table.results.arn]
  }

  statement {
    sid       = "AllowCreateLogGroupConsulta"
    effect    = "Allow"
    actions   = ["logs:CreateLogGroup"]
    resources = [aws_cloudwatch_log_group.consulta.arn]
  }

  statement {
    sid       = "AllowWriteLogsConsulta"
    effect    = "Allow"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.consulta.arn}:*"]
  }
}

resource "aws_iam_role_policy" "lambda_consulta" {
  name   = "${local.consulta_fn_name}-policy"
  role   = aws_iam_role.lambda_consulta.id
  policy = data.aws_iam_policy_document.lambda_consulta.json
}

resource "aws_iam_role" "lambda_reporte" {
  name               = "${local.reporte_fn_name}-role"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

data "aws_iam_policy_document" "lambda_reporte" {
  statement {
    sid       = "AllowQueryDynamoDB"
    effect    = "Allow"
    actions   = ["dynamodb:Query"]
    resources = [aws_dynamodb_table.results.arn]
  }

  statement {
    sid       = "AllowPutReportS3"
    effect    = "Allow"
    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.data.arn}/reports/*"]
  }

  statement {
    sid       = "AllowCreateLogGroupReporte"
    effect    = "Allow"
    actions   = ["logs:CreateLogGroup"]
    resources = [aws_cloudwatch_log_group.reporte.arn]
  }

  statement {
    sid       = "AllowWriteLogsReporte"
    effect    = "Allow"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.reporte.arn}:*"]
  }
}

resource "aws_iam_role_policy" "lambda_reporte" {
  name   = "${local.reporte_fn_name}-policy"
  role   = aws_iam_role.lambda_reporte.id
  policy = data.aws_iam_policy_document.lambda_reporte.json
}

# -----------------------------------------------------------------------------
# Lambda Packaging & Functions (no VPC config)
# -----------------------------------------------------------------------------

data "archive_file" "consulta" {
  type        = "zip"
  output_path = "${path.module}/build/consulta.zip"

  source {
    content  = file("${var.project_root}/functions/consulta/handler.py")
    filename = "handler.py"
  }

  dynamic "source" {
    for_each = local.fixture_files
    content {
      content  = file("${var.project_root}/fixtures/${source.value}")
      filename = "fixtures/${source.value}"
    }
  }
}

data "archive_file" "reporte" {
  type        = "zip"
  output_path = "${path.module}/build/reporte.zip"

  source {
    content  = file("${var.project_root}/functions/reporte/handler.py")
    filename = "handler.py"
  }
}

resource "aws_lambda_function" "consulta" {
  function_name    = local.consulta_fn_name
  role             = aws_iam_role.lambda_consulta.arn
  runtime          = "python3.11"
  handler          = "handler.lambda_handler"
  filename         = data.archive_file.consulta.output_path
  source_code_hash = data.archive_file.consulta.output_base64sha256
  timeout          = 10
  memory_size      = 256

  environment {
    variables = merge(
      local.base_env_vars,
      {
        WEATHER_ADAPTER        = var.weather_adapter
        FAIL_SOURCES           = var.fail_sources
        SOURCE_TIMEOUT_SECONDS = tostring(var.source_timeout_seconds)
        METNO_USER_AGENT       = var.metno_user_agent
        WEATHERAPI_API_KEY     = var.weatherapi_api_key
      }
    )
  }

  depends_on = [
    aws_cloudwatch_log_group.consulta,
    aws_iam_role_policy.lambda_consulta,
  ]
}

resource "aws_lambda_function" "reporte" {
  function_name    = local.reporte_fn_name
  role             = aws_iam_role.lambda_reporte.arn
  runtime          = "python3.11"
  handler          = "handler.lambda_handler"
  filename         = data.archive_file.reporte.output_path
  source_code_hash = data.archive_file.reporte.output_base64sha256
  timeout          = 10
  memory_size      = 256

  environment {
    variables = local.base_env_vars
  }

  depends_on = [
    aws_cloudwatch_log_group.reporte,
    aws_iam_role_policy.lambda_reporte,
  ]
}

# -----------------------------------------------------------------------------
# API Gateway v2 (HTTP API) with AWS_IAM Authorization
# -----------------------------------------------------------------------------

resource "aws_apigatewayv2_api" "http_api" {
  name          = "${local.name_prefix}-api"
  protocol_type = "HTTP"
}

resource "aws_apigatewayv2_integration" "consulta" {
  api_id                 = aws_apigatewayv2_api.http_api.id
  integration_type       = "AWS_PROXY"
  integration_uri        = aws_lambda_function.consulta.invoke_arn
  integration_method     = "POST"
  payload_format_version = "2.0"
}

resource "aws_apigatewayv2_integration" "reporte" {
  api_id                 = aws_apigatewayv2_api.http_api.id
  integration_type       = "AWS_PROXY"
  integration_uri        = aws_lambda_function.reporte.invoke_arn
  integration_method     = "POST"
  payload_format_version = "2.0"
}

resource "aws_apigatewayv2_route" "post_consultas" {
  api_id             = aws_apigatewayv2_api.http_api.id
  route_key          = "POST /consultas"
  authorization_type = "AWS_IAM"
  target             = "integrations/${aws_apigatewayv2_integration.consulta.id}"
}

resource "aws_apigatewayv2_route" "get_reportes" {
  api_id             = aws_apigatewayv2_api.http_api.id
  route_key          = "GET /reportes"
  authorization_type = "AWS_IAM"
  target             = "integrations/${aws_apigatewayv2_integration.reporte.id}"
}

resource "aws_apigatewayv2_stage" "default" {
  api_id      = aws_apigatewayv2_api.http_api.id
  name        = "$default"
  auto_deploy = true
}

resource "aws_lambda_permission" "apigw_consulta" {
  statement_id  = "AllowExecutionFromAPIGatewayConsulta"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.consulta.function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.http_api.execution_arn}/*/*"
}

resource "aws_lambda_permission" "apigw_reporte" {
  statement_id  = "AllowExecutionFromAPIGatewayReporte"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.reporte.function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.http_api.execution_arn}/*/*"
}
