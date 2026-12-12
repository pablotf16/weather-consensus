# WeatherConsensus (Hito 3 — TICS400)

Backend serverless síncrono para consultar fuentes meteorológicas en paralelo, calcular el consenso de temperatura (mediana y rango), almacenar evidencia cruda en **S3** y resúmenes indexados por empresa/día en **DynamoDB**, con infraestructura para emulación local en **MiniStack** (`http://localhost:4566`) y despliegue en **AWS** (`us-east-1`).

Para este hito la ejecución en **MiniStack es suficiente**; AWS queda como configuración opcional. La demo reproducible utiliza datos sintéticos, identificados como demostración.

Para más detalles sobre contratos de API, modelo de datos y matriz IAM, revisa [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

---

## Arquitectura

```mermaid
flowchart LR
    Client["Cliente (SigV4 AWS_IAM)"] --> APIGW["API Gateway v2 (HTTP API)"]
    APIGW -->|"POST /consultas"| Consulta["Lambda Consulta (Python 3.11)"]
    APIGW -->|"GET /reportes"| Reporte["Lambda Reporte (Python 3.11)"]

    Consulta -->|"3 fuentes en paralelo (timeout 2s)"| Sources["Fuentes Clima (fixture / providers / live)"]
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
│   ├── demo_local.py           # Demo automática A/B/C, reporte, fallos y persistencia
│   └── test_flow.py            # Cliente SigV4 y verificación E2E S3/DynamoDB
├── tests/
│   ├── test_handlers.py        # Pruebas del backend
│   ├── test_demo_local.py      # Restricciones y opciones de la demo local
│   └── test_frontend_*.py/.mjs # Pruebas del proxy y de la interfaz
└── requirements-dev.txt        # Dependencias locales para test_flow.py
```

---

## Requisitos previos

- **Podman o Docker** (para MiniStack local; Bazzite ya incluye Podman)
- **Terraform** `>= 1.5.0`
- **AWS CLI v2**, solo para configurar/comprobar credenciales de AWS real
- **Python** `3.11+`
- **Node.js 18+**, para las pruebas del frontend
- **Git**

---

## Guía de ejecución local (MiniStack)

### 1. Levantar MiniStack con persistencia
```bash
podman run -d \
  --name wc-ministack \
  -p 127.0.0.1:4566:4566 \
  -e PERSIST_STATE=1 -e S3_PERSIST=1 \
  -e STATE_DIR=/data/state -e S3_DATA_DIR=/data/s3 \
  -e AWS_ACCESS_KEY_ID=test -e AWS_SECRET_ACCESS_KEY=test \
  -e AWS_DEFAULT_REGION=us-east-1 \
  -v wc-ministack-data:/data \
  docker.io/ministackorg/ministack:1.6.0

curl -s http://localhost:4566/_ministack/health
```

Si el contenedor ya existe, usa `podman start wc-ministack`. También puedes reemplazar `podman` por `docker`. El puerto queda disponible solo en este equipo.

### 2. Instalar dependencias de desarrollo y correr pruebas
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
python3 -m unittest discover -s tests -v
node tests/test_frontend_autoload.mjs
```

Para la emulación local, usa una terminal con credenciales ficticias explícitas:

```bash
export AWS_ACCESS_KEY_ID=test AWS_SECRET_ACCESS_KEY=test
export AWS_DEFAULT_REGION=us-east-1 AWS_EC2_METADATA_DISABLED=true
```

Usa otra terminal con tus credenciales reales para AWS; no reutilices `test/test` allí.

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
La demo completa, con `weather_adapter = "fixture"` ya desplegado, se ejecuta en un comando desde la raíz del repositorio:

```bash
python3 scripts/demo_local.py --check   # preflight: no escribe datos
python3 scripts/demo_local.py           # demo A/B/C + evidencia
```

El guion completo, con el orden de comandos para la presentación y la recuperación ante fallos, está en [`docs/DEMO_RUNBOOK.md`](docs/DEMO_RUNBOOK.md).

Verifica A/B/C, objetos S3, resúmenes DynamoDB, reporte agregado, cobertura parcial y HTTP 503. Busca tres fechas vacías a partir de mañana para no mezclar resultados anteriores ni la consulta inicial del portal. Guarda evidencia y latencias reales del emulador en `evidencias/demo_local.json` (excluido de Git). Solo admite MiniStack HTTP local en puerto 4566 y utiliza credenciales ficticias; no despliega infraestructura. Terraform debe estar en `PATH`, o puedes indicar su ejecutable mediante `TF_BIN`. `--check` valida Terraform, Lambda, S3, DynamoDB y la API sin escribir datos.

Para comprobar persistencia, después de una demo exitosa:

```bash
podman restart wc-ministack
python3 scripts/demo_local.py --persistencia
```

`--persistencia` vuelve a leer los registros y objetos de la ejecución anterior; el reinicio es manual y el contenedor debe haberse creado con `S3_PERSIST=1`. `--output /ruta/resultado.json` permite elegir otro archivo y debe repetirse al verificar persistencia. Las temperaturas son sintéticas; estas comprobaciones no prueban IAM real ni APIs meteorológicas externas.

Los comandos individuales equivalentes son:

Para comprobar el agregado exacto A/B/C, elige un día sin registros previos y ejecuta cada caso una sola vez. Usa otro día para las pruebas de fallos: una consulta con cobertura parcial también crea un registro y modificaría el reporte.

```bash
# Elige fechas sin registros previos; cámbialas si repites el ensayo.
DIA_DEMO=$(date -u -d '+120 days' +%F)
DIA_FALLOS=$(date -u -d '+121 days' +%F)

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
El dashboard web sirve el **Sunlit Client Portal** (*Pronóstico de Consenso*: buscador de ubicación/hora, temperatura consensuada, grado de acuerdo, gráfico de convergencia, proveedores informados en cada respuesta, resumen de acuerdo diario y exportación CSV/JSON), firmando automáticamente cada petición con **AWS SigV4** desde un proxy local ligero:

```bash
# Contra MiniStack local (resuelve api_endpoint automáticamente desde Terraform)
python3 frontend/server.py --env local --port 8080

# Contra AWS real (usando credenciales activas en tu entorno)
python3 frontend/server.py --env aws --port 8080
```

Luego abre `http://127.0.0.1:8080` en tu navegador. Al entrar se consulta Santiago Centro para la hora UTC actual. Selecciona otra ciudad/hora para una nueva consulta.

- Con `weather_adapter = "fixture"`, el portal muestra **Datos de demostración**: las temperaturas son sintéticas y no cambian con el clima. Es el modo para la exposición reproducible A/B/C y fallos.
- Con `weather_adapter = "providers"`, consulta Open-Meteo GFS, MET Norway y WeatherAPI. Requiere conexión, un `metno_user_agent` con contacto y la clave de WeatherAPI; elige una hora disponible en las tres fuentes. Dos respuestas válidas permiten consenso parcial.
- **Acuerdo no es exactitud:** el umbral de rango ≤ 3 °C (máximo menos mínimo) es una regla del proyecto. No equivale a una banda de ±1,5 °C alrededor de la mediana. No se ha validado contra observaciones meteorológicas.
- Cada reporte usa hasta 100 consultas por empresa/día. Si hay más, se advierte **Reporte truncado** y CSV/JSON incluyen el indicador `truncated`. Al cambiar de fecha se limpian los indicadores y una respuesta antigua no reemplaza la selección actual.
- El proxy firma con la identidad del operador y por defecto escucha en `127.0.0.1`. Valida Host, Origin/Referer y Sec-Fetch-Site antes de reenviar las peticiones; POST exige JSON. No es un portal público multiusuario; la autorización por empresa sigue en API Gateway/Lambda.

### Alcance comprobado del prototipo

La suite Python incluye una prueba que ejecuta las pruebas JavaScript; no deben sumarse ambos conteos como si fueran pruebas independientes. Cubre consenso, fallos, límites temporales, aislamiento por empresa, caché, protección del proxy, restricciones de la demo y estados del portal. Las pruebas unitarias usan servicios simulados; la evidencia de MiniStack se obtiene con `scripts/demo_local.py` después de desplegar. No prueban IAM real ni disponibilidad de las APIs externas.

La infraestructura mantiene logs por **7 días**. Aún no configura alarmas ni eliminación de datos a 30 días; el TTL de DynamoDB corresponde solo a la caché MET Norway. Esas políticas deben considerarse mejoras propuestas al estimar costos, no funciones ya implementadas.

---

## Guía opcional de despliegue en AWS (`us-east-1`)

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

Si el despliegue usa `WEATHER_ADAPTER=providers` o `live`, usa `--live` en lugar de `--case`:

```bash
python3 scripts/test_flow.py --env aws --live --lat -33.4489 --lon -70.6693 \
  --target-time-utc 2026-12-15T15:00:00Z
```

Elige una hora cubierta por las fuentes configuradas. Este modo omite los controles de prueba y admite dos o tres fuentes válidas, sin exigir las temperaturas sintéticas A/B/C. El adaptador `providers` ya integra Open-Meteo GFS, MET Norway y WeatherAPI y se configura desde Terraform. El adaptador genérico `live` es una alternativa para endpoints propios y requiere configurar `SOURCE_1_URL`, `SOURCE_2_URL` y `SOURCE_3_URL` en Lambda. Cada respuesta directa del proveedor debe incluir su fecha de validez en `target_time_utc`; una temperatura sin fecha o de otra hora se descarta.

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

Los fixtures A/B/C usan nombres de los tres proveedores actuales y temperaturas sintéticas conocidas. No consultan esas APIs. Las etiquetas del portal siempre provienen de la respuesta.
