provider "aws" {
  region                      = "us-east-1"
  access_key                  = "test"
  secret_key                  = "test"
  s3_use_path_style           = true
  skip_credentials_validation = true
  skip_metadata_api_check     = true
  skip_requesting_account_id  = true

  endpoints {
    apigatewayv2 = var.ministack_endpoint
    dynamodb     = var.ministack_endpoint
    iam          = var.ministack_endpoint
    lambda       = var.ministack_endpoint
    logs         = var.ministack_endpoint
    s3           = var.ministack_endpoint
    sts          = var.ministack_endpoint
  }
}

module "backend" {
  source = "../../modules/backend"

  environment             = "local"
  project_root            = abspath("${path.module}/../../..")
  bucket_name             = var.bucket_name
  ddb_table_name          = var.ddb_table_name
  s3_force_destroy        = true
  weather_adapter         = var.weather_adapter
  fail_sources            = var.fail_sources
  lambda_aws_endpoint_url = var.lambda_aws_endpoint_url
  tenant_map              = var.tenant_map
  allow_tenant_header     = var.allow_tenant_header
  weatherapi_api_key      = var.weatherapi_api_key
  metno_user_agent        = var.metno_user_agent
}
