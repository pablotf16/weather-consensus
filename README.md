# WeatherConsensus (Hito 3 — TICS400)

Backend serverless síncrono para consultar fuentes meteorológicas en paralelo, calcular el consenso de temperatura (mediana y rango), almacenar evidencia cruda en **S3** y resúmenes indexados por empresa/día en **DynamoDB**, con soporte idéntico para emulación local en **MiniStack** (`http://localhost:4566`) y despliegue en **AWS** (`us-east-1`).

Para más detalles sobre contratos de API, modelo de datos y matriz IAM, revisa [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

---

## Arquitectura

```mermaid
flowchart LR
    Client["Cliente (SigV4 AWS_IAM)"] --> APIGW["API Gateway v2 (HTTP API)"]
    APIGW -->|"POST /consultas"| Consulta["Lambda Consulta (Python 3.11)"]
    APIGW -->|"GET /reportes"| Reporte["Lambda Reporte (Python 3.11)"]

    Consulta -->|"3 fuentes en paralelo (timeout 2s)"| Sources["Fuentes Clima (fixture / live)"]
    Consulta -->|"PutObject raw/{empresa}/{day}/{request_id}.json"| S3[("S3 Bucket Privado")]
    Consulta -->|"PutItem PK=TENANT#empresa#DAY#day"| DDB[("DynamoDB wc-results")]

    Reporte -->|"Query (Limit=100)"| DDB
    Reporte -->|"PutObject reports/{empresa}/{day}/reporte.json"| S3
```

### Simplificaciones obligatorias (Hito 3)
- **Flujo 100% síncrono** (HTTP 200 o 503 en la misma petición).
- **Sin colas ni redes privadas:** no utiliza SQS, SNS, DLQ, notificaciones de S3 ni VPC/NAT.
- **Sin dependencias externas en Lambdas:** Python 3.11 usando librería estándar + `boto3` provisto por el runtime.

---

## Estructura del repositorio

```text
weather-consensus/
├── .antigravity/rules.md       # Reglas de arquitectura para agentes
├── AGENTS.md                   # Contexto del proyecto
├── README.md                   # Guía principal de uso y despliegue
├── docs/
│   └── ARCHITECTURE.md         # Contratos de API, modelo de datos e IAM
├── fixtures/
│   ├── case_a.json             # Caso A: 18, 20, 21 °C (rango 3 °C)
│   ├── case_b.json             # Caso B: 18, 19, 20 °C (rango 2 °C)
│   └── case_c.json             # Caso C: 16, 20, 25 °C (rango 9 °C)
├── functions/
│   ├── consulta/handler.py     # Lambda POST /consultas
│   └── reporte/handler.py      # Lambda GET /reportes
├── infra/
│   ├── modules/backend/        # Módulo Terraform compartido
│   └── envs/
│       ├── local/              # Entorno MiniStack (localhost:4566)
│       └── aws/                # Entorno AWS (us-east-1)
├── scripts/
│   └── test_flow.py            # Cliente SigV4 y verificación E2E S3/DynamoDB
├── tests/
│   └── test_handlers.py        # Pruebas unitarias (unittest)
└── requirements-dev.txt        # Dependencias locales para test_flow.py
```

---

## Requisitos previos

- **Docker Engine / Docker Desktop** (para MiniStack local)
- **Terraform** `>= 1.5.0`
- **AWS CLI v2**
- **Python** `3.11+`
- **Git**

---

## Guía de ejecución local (MiniStack)

### 1. Levantar MiniStack con persistencia
```bash
docker run -d \
  --name ministack \
  -p 4566:4566 \
  -e PERSIST_STATE=1 \
  -v ministack-data:/var/lib/ministack \
  ministackorg/ministack:latest

curl -s http://localhost:4566/_ministack/health
```

### 2. Instalar dependencias de desarrollo y correr pruebas unitarias
```bash
pip install -r requirements-dev.txt
python3 -m unittest discover -s tests -v
```

### 3. Desplegar infraestructura local con Terraform
```bash
terraform -chdir=infra fmt -check -recursive
terraform -chdir=infra/envs/local init
terraform -chdir=infra/envs/local validate
terraform -chdir=infra/envs/local plan -out=local.tfplan
terraform -chdir=infra/envs/local apply local.tfplan
```

### 4. Ejecutar pruebas End-to-End con firma SigV4
```bash
# Casos base (A, B y C)
python3 scripts/test_flow.py --env local --case A
python3 scripts/test_flow.py --env local --case B
python3 scripts/test_flow.py --env local --case C

# Cobertura parcial (1 fuente falla -> HTTP 200 con partial_coverage=true)
python3 scripts/test_flow.py --env local --case A --fail-sources source_1

# Fallo de consenso (< 2 fuentes válidas -> HTTP 503 con request_id y causa)
python3 scripts/test_flow.py --env local --case A --fail-sources source_1,source_2

# Reporte diario agregado
python3 scripts/test_flow.py --env local --report
```

---

## Guía de despliegue en AWS (`us-east-1`)

Asegúrate de tener credenciales AWS activas (`aws sts get-caller-identity`). Dado que los nombres de buckets S3 son globales, pasa un nombre único con `-var="bucket_name=..."`:

```bash
terraform -chdir=infra/envs/aws init
terraform -chdir=infra/envs/aws validate
terraform -chdir=infra/envs/aws plan -var="bucket_name=wc-data-aws-tu-sufijo" -out=aws.tfplan
terraform -chdir=infra/envs/aws apply aws.tfplan
```

Probar contra AWS con firma SigV4:
```bash
python3 scripts/test_flow.py --env aws --case A
python3 scripts/test_flow.py --env aws --report
```

---

## Variables de entorno de las Lambdas

| Variable | Función | Descripción | Valor por defecto |
| :--- | :--- | :--- | :--- |
| `S3_BUCKET` | Ambas | Bucket S3 privado de destino | Inyectado por Terraform |
| `DDB_TABLE` | Ambas | Tabla DynamoDB de resúmenes | `wc-results` |
| `AWS_ENDPOINT_URL` | Ambas | Endpoint local (solo en `local`) | `http://localhost:4566` |
| `WEATHER_ADAPTER` | Consulta | Modo de fuentes (`fixture` o `live`) | `fixture` |
| `FAIL_SOURCES` | Consulta | Fuentes a fallar en modo `fixture` | `""` |
| `SOURCE_TIMEOUT_SECONDS` | Consulta | Timeout por fuente en segundos | `2.0` |

## Outputs de Terraform

Ambos entornos (`infra/envs/local` e `infra/envs/aws`) exponen:
- `api_endpoint`: URL base de API Gateway HTTP API.
- `s3_bucket_name`: Nombre del bucket S3 privado.
- `ddb_table_name`: Nombre de la tabla DynamoDB.
- `lambda_consulta_name` / `lambda_reporte_name`: Nombres de las funciones Lambda.
- `lambda_consulta_role_arn` / `lambda_reporte_role_arn`: ARNs de los roles IAM independientes.
