provider "aws" {
  region = var.aws_region
}

module "backend" {
  source = "../../modules/backend"

  environment             = "aws"
  project_root            = abspath("${path.module}/../../..")
  bucket_name             = var.bucket_name
  ddb_table_name          = var.ddb_table_name
  s3_force_destroy        = false
  weather_adapter         = var.weather_adapter
  fail_sources            = var.fail_sources
  lambda_aws_endpoint_url = ""
  tenant_map              = var.tenant_map
  allow_tenant_header     = false
  weatherapi_api_key      = var.weatherapi_api_key
  metno_user_agent        = var.metno_user_agent
}
