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
  description = "Weather adapter mode (fixture or live)"
  type        = string
  default     = "fixture"
}

variable "fail_sources" {
  description = "Comma-separated list of sources to simulate failure"
  type        = string
  default     = ""
}
