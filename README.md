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
├── frontend/
│   ├── server.py               # Servidor web local + proxy firmador AWS SigV4
│   └── static/                 # Sunlit Client Portal — Pronóstico de Consenso (HTML, CSS y JS)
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
Para consultar los proveedores reales desde MiniStack, copia `infra/envs/local/terraform.tfvars.example` a `infra/envs/local/terraform.tfvars`, selecciona `weather_adapter = "providers"` y configura `weatherapi_api_key` y `metno_user_agent`. La clave se pasa al módulo como variable sensible; no compartas el archivo de variables, el estado ni los planes de Terraform. El modo `fixture` permite ejecutar las pruebas sin clave ni consultas externas.

```bash
terraform -chdir=infra fmt -check -recursive
terraform -chdir=infra/envs/local init
terraform -chdir=infra/envs/local validate
terraform -chdir=infra/envs/local plan -out=local.tfplan
terraform -chdir=infra/envs/local apply local.tfplan
```

### 4. Ejecutar pruebas End-to-End con firma SigV4
Para comprobar el agregado exacto A/B/C, elige un día sin registros previos y ejecuta cada caso una sola vez. Usa otro día para las pruebas de fallos: una consulta con cobertura parcial también crea un registro y modificaría el reporte.

```bash
DIA_DEMO=2026-12-15
DIA_FALLOS=2026-12-16

# Casos base (A, B y C)
python3 scripts/test_flow.py --env local --case A --day "$DIA_DEMO"
python3 scripts/test_flow.py --env local --case B --day "$DIA_DEMO"
python3 scripts/test_flow.py --env local --case C --day "$DIA_DEMO"

# Exige 3 registros, rango promedio 4.67 °C y proporción 0.6667
python3 scripts/test_flow.py --env local --report --day "$DIA_DEMO" --expect-abc-report

# Cobertura parcial (1 fuente falla -> HTTP 200 con partial_coverage=true)
python3 scripts/test_flow.py --env local --case A --day "$DIA_FALLOS" --fail-sources source_1

# Fallo de consenso (< 2 fuentes válidas -> HTTP 503 con request_id y causa)
python3 scripts/test_flow.py --env local --case A --day "$DIA_FALLOS" --fail-sources source_1,source_2
```

### 5. Levantar el Portal de Cliente (Frontend + Proxy SigV4)
El dashboard web sirve el **Sunlit Client Portal** (*Pronóstico de Consenso*: buscador de ubicación/hora, temperatura consensuada, nivel de confianza, gráfico de convergencia, transparencia de los 3 proveedores, resumen de confiabilidad diaria y exportación CSV/JSON), firmando automáticamente cada petición con **AWS SigV4** desde un proxy local ligero:

```bash
# Contra MiniStack local (resuelve api_endpoint automáticamente desde Terraform)
python3 frontend/server.py --env local --port 8080

# Contra AWS real (usando credenciales activas en tu entorno)
python3 frontend/server.py --env aws --port 8080
```

Luego abre `http://127.0.0.1:8080` en tu navegador.

---

## Guía de despliegue en AWS (`us-east-1`)

Asegúrate de tener credenciales AWS activas (`aws sts get-caller-identity`). Copia `infra/envs/aws/terraform.tfvars.example` a `infra/envs/aws/terraform.tfvars` y edita el nombre globalmente único del bucket y `tenant_map` antes de generar el plan. Terraform rechaza un mapa vacío o identificadores de empresa inválidos.

`tenant_map` asocia el ARN completo del usuario o rol IAM **que invoca la API** a una empresa autorizada. Usa el ARN IAM estable del rol, por ejemplo `arn:aws:iam::123456789012:role/team/WeatherClient`; sus sesiones temporales STS se resuelven automáticamente y pueden cambiar de nombre. El rol de ejecución de Lambda es una identidad diferente. Esta asociación no otorga permisos AWS: el cliente también necesita `execute-api:Invoke` sobre las rutas correspondientes.

En AWS una identidad no incluida en el mapa recibe HTTP 403; `x-empresa` no permite elegir otra empresa. En local, el mapa predeterminado asigna el principal raíz del emulador a `local-root`; el header se usa solo como alternativa para identidades sin asociación, con `ALLOW_TENANT_HEADER=true`.

```bash
terraform -chdir=infra/envs/aws init
terraform -chdir=infra/envs/aws validate
terraform -chdir=infra/envs/aws plan -out=aws.tfplan
terraform -chdir=infra/envs/aws apply aws.tfplan
```

Probar contra AWS con firma SigV4:
```bash
python3 scripts/test_flow.py --env aws --case A
python3 scripts/test_flow.py --env aws --report
```

Si el despliegue usa `WEATHER_ADAPTER=live`, usa `--live` en lugar de `--case`:

```bash
python3 scripts/test_flow.py --env aws --live --lat -33.4489 --lon -70.6693 \
  --target-time-utc 2026-12-15T15:00:00Z
```

Elige una hora cubierta por las fuentes configuradas. Este modo omite los controles de prueba y admite dos o tres fuentes válidas, sin exigir las temperaturas sintéticas A/B/C. El adaptador genérico todavía requiere configurar `SOURCE_1_URL`, `SOURCE_2_URL` y `SOURCE_3_URL` en Lambda; la integración de los proveedores reales y su configuración en Terraform siguen pendientes. Cada respuesta directa del proveedor debe incluir su fecha de validez en `target_time_utc`; una temperatura sin fecha o de otra hora se descarta.

---

## Variables de entorno de las Lambdas

| Variable | Función | Descripción | Valor por defecto |
| :--- | :--- | :--- | :--- |
| `S3_BUCKET` | Ambas | Bucket S3 privado de destino | Inyectado por Terraform |
| `DDB_TABLE` | Ambas | Tabla DynamoDB de resúmenes | `wc-results` |
| `AWS_ENDPOINT_URL` | Ambas | Endpoint local (solo en `local`) | `http://localhost:4566` |
| `ENVIRONMENT` | Ambas | Entorno de despliegue (`local` o `aws`) | Inyectado por Terraform |
| `TENANT_MAP_JSON` | Ambas | Asociación explícita de ARN IAM a empresa | Inyectado desde `tenant_map` |
| `ALLOW_TENANT_HEADER` | Ambas | Alternativa por header, efectiva solo en local | `true` local / `false` AWS |
| `WEATHER_ADAPTER` | Consulta | Modo de fuentes (`fixture`, `live` o `providers`) | `fixture` |
| `FAIL_SOURCES` | Consulta | Fuentes a fallar en modo `fixture` | `""` |
| `SOURCE_TIMEOUT_SECONDS` | Consulta | Presupuesto global para esperar las tres fuentes, sin incluir persistencia | `2.0` |
| `METNO_USER_AGENT` | Consulta | Header `User-Agent` obligatorio para MET Norway | `WeatherConsensus/1.0 (...)` |
| `WEATHERAPI_API_KEY` | Consulta | Clave API de WeatherAPI (`sensitive` en Terraform) | `""` |

## Outputs de Terraform

Ambos entornos (`infra/envs/local` e `infra/envs/aws`) exponen:
- `api_endpoint`: URL base de API Gateway HTTP API.
- `s3_bucket_name`: Nombre del bucket S3 privado.
- `ddb_table_name`: Nombre de la tabla DynamoDB.
- `lambda_consulta_name` / `lambda_reporte_name`: Nombres de las funciones Lambda.
- `lambda_consulta_role_arn` / `lambda_reporte_role_arn`: ARNs de los roles IAM independientes.
