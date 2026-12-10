variable "environment" {
  description = "Deployment environment (local or aws)"
  type        = string
}

variable "project_name" {
  description = "Short project prefix for resource naming"
  type        = string
  default     = "wc"
}

variable "project_root" {
  description = "Absolute path to the repository root containing functions/ and fixtures/"
  type        = string
}

variable "bucket_name" {
  description = "Private S3 bucket name for raw payloads and reports"
  type        = string
}

variable "ddb_table_name" {
  description = "DynamoDB table name for consensus summaries"
  type        = string
  default     = "wc-results"
}

variable "s3_force_destroy" {
  description = "Allow destroying non-empty S3 bucket (true for local only)"
  type        = bool
  default     = false
}

variable "weather_adapter" {
  description = "Weather data adapter for Lambda Consulta (fixture or live)"
  type        = string
  default     = "fixture"
}

variable "fail_sources" {
  description = "Comma-separated list of sources to fail in fixture mode"
  type        = string
  default     = ""
}

variable "source_timeout_seconds" {
  description = "Per-source query timeout in seconds"
  type        = number
  default     = 2.0
}

variable "lambda_aws_endpoint_url" {
  description = "Optional AWS endpoint URL injected into Lambdas (e.g. MiniStack)"
  type        = string
  default     = ""
}

variable "tenant_map" {
  description = "Explicit mapping of IAM principal ARN to authorized tenant ID"
  type        = map(string)
  default     = {}
}

variable "allow_tenant_header" {
  description = "Allow x-empresa/x-tenant-id header fallback (local environment only)"
  type        = bool
  default     = false
}
