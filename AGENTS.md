# Contexto y Reglas de Arquitectura — WeatherConsensus

- **Proveedor Cloud y Local:** AWS (`us-east-1`) y emulación local exclusiva con **MiniStack** (`http://localhost:4566`).
- **Simplificación Obligatoria:** NO incluir SQS, SNS, DLQ, notificaciones de S3 ni conexiones a VPC/NAT.
- **Flujo Síncrono:**
  - `POST /consultas` -> API Gateway HTTP API (AWS_IAM) -> `Lambda Consulta` -> 3 fuentes en paralelo -> S3 (`raw/{empresa}/{día}/{request_id}.json`) + DynamoDB (`PK=TENANT#empresa#DAY#día`, `SK=request_id`) -> HTTP 200 en la misma petición.
  - `GET /reportes` -> API Gateway HTTP API (AWS_IAM) -> `Lambda Reporte` -> Query DynamoDB (máx 100 ítems) -> S3 (`reports/`) -> HTTP 200.
- **Resiliencia:**
  - >= 2 fuentes válidas: HTTP 200 (con cobertura parcial explícita si falta 1).
  - < 2 fuentes válidas o fallo de escritura en S3/DynamoDB: HTTP 503 con causa y `request_id`.
- **Seguridad IAM:** Dos roles separados sin comodines `Action: "*"` ni `Resource: "*"`.
- **Lenguaje Backend:** Python 3.11 usando `boto3` y librerías estándar (`urllib.request` / `concurrent.futures`) para evitar dependencias pesadas en el empaquetado `.zip`.
