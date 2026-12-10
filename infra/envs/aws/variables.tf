variable "aws_region" {
  description = "AWS region for deployment"
  type        = string
  default     = "us-east-1"
}

variable "bucket_name" {
  description = "Globally unique private S3 bucket name in AWS"
  type        = string
  default     = "wc-data-aws-tics400"
}

variable "ddb_table_name" {
  description = "DynamoDB table name in AWS"
  type        = string
  default     = "wc-results"
}

variable "weather_adapter" {
  description = "Weather adapter mode (fixture or live)"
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

  validation {
    condition     = length(var.tenant_map) > 0
    error_message = "Configure tenant_map with at least one authorized IAM user or role before deploying to AWS."
  }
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
