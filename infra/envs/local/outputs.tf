output "api_endpoint" {
  description = "Base URL of the local HTTP API Gateway"
  value       = module.backend.api_endpoint
}

output "weather_adapter" {
  description = "Weather adapter mode configured for this environment"
  value       = var.weather_adapter
}

output "s3_bucket_name" {
  description = "Private S3 bucket name"
  value       = module.backend.s3_bucket_name
}

output "ddb_table_name" {
  description = "DynamoDB results table name"
  value       = module.backend.ddb_table_name
}

output "lambda_consulta_name" {
  description = "Name of the Consulta Lambda function"
  value       = module.backend.lambda_consulta_name
}

output "lambda_reporte_name" {
  description = "Name of the Reporte Lambda function"
  value       = module.backend.lambda_reporte_name
}

output "lambda_consulta_role_arn" {
  description = "IAM role ARN for Lambda Consulta"
  value       = module.backend.lambda_consulta_role_arn
}

output "lambda_reporte_role_arn" {
  description = "IAM role ARN for Lambda Reporte"
  value       = module.backend.lambda_reporte_role_arn
}
