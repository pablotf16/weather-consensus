variable "ministack_endpoint" {
  description = "MiniStack local AWS emulator endpoint URL"
  type        = string
  default     = "http://localhost:4566"
}

variable "lambda_aws_endpoint_url" {
  description = "Endpoint URL injected into Lambda environment variables for MiniStack"
  type        = string
  default     = "http://localhost:4566"
}

variable "bucket_name" {
  description = "Private S3 bucket name in MiniStack"
  type        = string
  default     = "wc-data-local"
}

variable "ddb_table_name" {
  description = "DynamoDB table name in MiniStack"
  type        = string
  default     = "wc-results"
}

variable "weather_adapter" {
  description = "Weather adapter mode (fixture, live or providers)"
  type        = string
  default     = "fixture"
}

variable "fail_sources" {
  description = "Comma-separated list of sources to simulate failure"
  type        = string
  default     = ""
}

variable "tenant_map" {
  description = "Explicit mapping of IAM principal ARN to authorized tenant ID"
  type        = map(string)
  default = {
    "arn:aws:iam::000000000000:root" = "local-root"
  }
}

variable "allow_tenant_header" {
  description = "Allow x-empresa/x-tenant-id header fallback in local environment"
  type        = bool
  default     = true
}

variable "weatherapi_api_key" {
  description = "API key for WeatherAPI when weather_adapter = providers"
  type        = string
  default     = ""
  sensitive   = true
}

variable "metno_user_agent" {
  description = "Identifying User-Agent header required by MET Norway API"
  type        = string
  default     = "WeatherConsensus/1.0 (https://github.com/pablotf16/weather-consensus)"
}
