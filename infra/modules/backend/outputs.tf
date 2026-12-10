output "api_endpoint" {
  description = "Base URL of the HTTP API Gateway"
  value       = aws_apigatewayv2_api.http_api.api_endpoint
}

output "s3_bucket_name" {
  description = "Private S3 bucket name"
  value       = aws_s3_bucket.data.bucket
}

output "ddb_table_name" {
  description = "DynamoDB results table name"
  value       = aws_dynamodb_table.results.name
}

output "lambda_consulta_name" {
  description = "Name of the Consulta Lambda function"
  value       = aws_lambda_function.consulta.function_name
}

output "lambda_reporte_name" {
  description = "Name of the Reporte Lambda function"
  value       = aws_lambda_function.reporte.function_name
}

output "lambda_consulta_role_arn" {
  description = "IAM role ARN for Lambda Consulta"
  value       = aws_iam_role.lambda_consulta.arn
}

output "lambda_reporte_role_arn" {
  description = "IAM role ARN for Lambda Reporte"
  value       = aws_iam_role.lambda_reporte.arn
}
