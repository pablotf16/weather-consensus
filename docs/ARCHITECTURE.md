# Arquitectura y Contratos — WeatherConsensus (Hito 3)

## 1. Decisiones de diseño

1. **Procesamiento síncrono en una sola petición:** `POST /consultas` consulta las 3 fuentes en paralelo usando `ThreadPoolExecutor(max_workers=3)` con un presupuesto global de espera de `2.0` segundos, calcula el consenso, persiste en S3 y DynamoDB, y responde directamente al cliente. Las escrituras y el inicio de Lambda agregan tiempo; no se promete una respuesta HTTP completa en dos segundos. Los resultados tardíos se descartan y los hilos ya iniciados deben terminar sus operaciones de red acotadas por timeout.
2. **Sin VPC ni NAT Gateway:** Las Lambdas se ejecutan en la red gestionada de AWS para acceder a S3, DynamoDB y APIs externas sin costos de NAT Gateway ni latencias de ENI.
3. **Empaquetado ligero:** Las funciones `functions/consulta/handler.py` y `functions/reporte/handler.py` solo usan librería estándar de Python 3.11 y `boto3` (incluido en el runtime Lambda), evitando capas o paquetes externos en los `.zip`.
4. **Aislamiento multi-tenant por IAM:** `event.requestContext.authorizer.iam.userArn` se autoriza mediante el mapa explícito `tenant_map`, que ambas Lambdas reciben como `TENANT_MAP_JSON`. No se normalizan nombres de usuarios para inventar una empresa. Para un rol se configura su ARN IAM estable, con ruta si corresponde; sus sesiones STS se reconocen conservando la partición, la cuenta y el nombre del rol. STS no incluye la ruta del rol y el nombre del rol es único dentro de la cuenta. La asociación completa de una sesión STS configurada manualmente en la variable de entorno solo autoriza esa sesión. Un mapa inválido devuelve HTTP 503; una identidad sin asociación devuelve HTTP 403. Solo en `ENVIRONMENT=local` y con `ALLOW_TENANT_HEADER=true` se permite el header `x-empresa` como alternativa para una identidad sin asociación. El mapa IAM tiene precedencia sobre ese header.

---

## 2. Contrato de API

### `POST /consultas`

**Body (JSON):**
```json
{
  "lat": -33.4489,
  "lon": -70.6693,
  "target_time_utc": "2026-12-09T15:00:00Z",
  "case": "A",
  "day": "2026-12-09",
  "fail_sources": "source_1"
}
```
- `lat` y `lon`: coordenadas finitas (`-90 <= lat <= 90`, `-180 <= lon <= 180`). Obligatorias en modo `live`; opcionales en `fixture` (por defecto Santiago `-33.4489, -70.6693`).
- `target_time_utc`: timestamp ISO-8601 con zona horaria (`Z` u offset, nunca naive); se normaliza a la hora UTC (`YYYY-MM-DDTHH:00:00Z`). Si también se envía `day`, ambos deben coincidir en la fecha UTC.
- `case` y `fail_sources`: controles de prueba **solo permitidos en `WEATHER_ADAPTER=fixture`** (en modo `live` devuelven HTTP `400 TEST_CONTROLS_DISABLED`).
- **Validación física por fuente:** solo se aceptan temperaturas finitas en `[-90.0, 65.0]` °C correspondientes al instante UTC solicitado. Las series horarias deben contener ese instante exacto; los formatos directos `temperature_c` y `current.temperature_2m` deben incluir `target_time_utc` con zona horaria en el objeto principal de la respuesta del proveedor. Si falta o no coincide, la fuente es inválida. La hora de obtención y la fecha de emisión no sustituyen a la fecha de validez.
- **Metadatos temporales:** cada lectura registra `retrieved_at_utc` (momento de obtención) e `issued_at_utc` (`null` si el proveedor no entrega fecha de emisión del pronóstico).

Para comprobar un despliegue configurado en modo `live`, usa `scripts/test_flow.py --live --lat ... --lon ... --target-time-utc ...`. Este modo omite `case` y `fail_sources`, admite cobertura parcial de dos fuentes y no compara los resultados con los valores sintéticos A/B/C. Si omites `--day`, el backend deriva la fecha de la hora objetivo; `--day` explícito debe ser consistente con ella. Los adaptadores de los tres proveedores reales siguen pendientes: esta opción permite probar el contrato del adaptador genérico existente.

**Respuesta HTTP `200` (consenso válido, `>= 2` fuentes):**
```json
{
  "request_id": "550e8400-e29b-41d4-a716-446655440000",
  "empresa": "acme",
  "day": "2026-12-09",
  "s3_raw_key": "raw/acme/2026-12-09/550e8400-e29b-41d4-a716-446655440000.json",
  "summary": {
    "PK": "TENANT#acme#DAY#2026-12-09",
    "SK": "550e8400-e29b-41d4-a716-446655440000",
    "empresa": "acme",
    "day": "2026-12-09",
    "request_id": "550e8400-e29b-41d4-a716-446655440000",
    "timestamp_utc": "2026-12-09T23:00:00+00:00",
    "median_c": 20.0,
    "range_c": 3.0,
    "sources_valid": 3,
    "partial_coverage": false,
    "within_threshold": true,
    "s3_raw_key": "raw/acme/2026-12-09/550e8400-e29b-41d4-a716-446655440000.json"
  },
  "raw": { "...": "..." }
}
```
- Si responde exactamente **2 de 3 fuentes**, devuelve HTTP `200` con `partial_coverage: true` y `raw.coverage: "partial"`.

**Respuesta HTTP `503` (`< 2` fuentes válidas o fallo de almacenamiento):**
```json
{
  "request_id": "550e8400-e29b-41d4-a716-446655440000",
  "empresa": "acme",
  "day": "2026-12-09",
  "error": "INSUFFICIENT_SOURCES",
  "cause": "Only 1 of 3 sources responded validly (minimum 2 required)",
  "sources_valid": 1,
  "readings": [],
  "errors": []
}
```
- Si falla la escritura en S3 o DynamoDB, devuelve HTTP `503` con `error: "STORAGE_ERROR"`, `cause` y `request_id`.
- Si el JSON o formato de `day` es inválido, devuelve HTTP `400`.

---

### `GET /reportes?day=YYYY-MM-DD`

- `day`: parámetro query string opcional (por defecto fecha UTC actual).
- Consulta DynamoDB con `Limit = 100` sobre `PK = TENANT#{empresa}#DAY#{day}`.

**Respuesta HTTP `200`:**
```json
{
  "request_id": "a1b2c3d4-...",
  "empresa": "acme",
  "day": "2026-12-09",
  "generated_at_utc": "2026-12-09T23:05:00+00:00",
  "count": 3,
  "limit": 100,
  "truncated": false,
  "avg_range_c": 4.67,
  "within_3c_count": 2,
  "within_3c_ratio": 0.6667,
  "partial_coverage_count": 0,
  "s3_report_key": "reports/acme/2026-12-09/reporte.json"
}
```

---

## 3. Modelo de datos

### S3 (Bucket privado con `AES256` y Public Access Block)
- **Lotes crudos:** `raw/{empresa}/{day}/{request_id}.json`
- **Reportes diarios:** `reports/{empresa}/{day}/reporte.json`

### DynamoDB (`wc-results`, `PAY_PER_REQUEST`, TTL habilitado en atributo `ttl`)
- **Consensos:**
  - **Partition Key (`PK`, String):** `TENANT#{empresa}#DAY#{day}`
  - **Sort Key (`SK`, String):** `{request_id}`
  - **Atributos almacenados (resumen `<= 1 KB`):** `empresa`, `day`, `request_id`, `target_time_utc`, `retrieved_at_utc`, `lat`, `lon`, `median_c`, `range_c`, `sources_valid`, `partial_coverage`, `within_threshold`, `s3_raw_key`.
- **Caché de MET Norway (en la misma tabla):**
  - **Partition Key (`PK`, String):** `CACHE#metno#{lat:.4f}#{lon:.4f}`
  - **Sort Key (`SK`, String):** `FORECAST`
  - **Atributos:** `hourly_temps_json`, `expires_at_epoch`, `issued_at_utc`, `last_modified`, `etag`, `ttl`.
  - La aplicación siempre valida `expires_at_epoch > now` al leer (no depende únicamente del borrado asíncrono del TTL de DynamoDB) y usa `If-Modified-Since` / `If-None-Match` (`304 Not Modified`) cuando la entrada caduca.
  - `max-age` tiene precedencia sobre `Expires` y se descuenta `Age`. Un vencimiento pasado o `max-age=0` no se reemplaza por los 30 minutos predeterminados; ese plazo se usa si no hay información de vencimiento.
  - Las lecturas de caché son consistentes, sin reintentos y con timeouts de conexión y lectura de como máximo 100 ms, ajustados al presupuesto restante. Si ese presupuesto ya terminó, no se inicia una nueva llamada HTTP a MET Norway.
  - El pronóstico válido se recoge antes de escribir la caché. La escritura opcional se realiza de forma síncrona después de recoger las fuentes, con timeouts de conexión y lectura de 100 ms y sin reintentos; sus fallos no invalidan la temperatura obtenida. Ese tiempo se suma al de la respuesta completa. S3 y el resumen DynamoDB siguen siendo obligatorios para devolver HTTP 200.

---

## 4. Proveedores externos, caché y cuotas (`WEATHER_ADAPTER=providers`)

Se consultan **tres proveedores** en paralelo (no se afirma independencia absoluta de modelos numéricos):
1. **Open-Meteo (`source_1`, `open_meteo_gfs`):** fijado explícitamente al modelo **GFS** (`models=gfs_seamless`). `issued_at_utc = null`.
2. **MET Norway (`source_2`, `met_norway`):** Locationforecast 2.0 (`compact`). En Chile utiliza ECMWF; obligatorio enviar `User-Agent` identificable y respetar `Expires` mediante caché en DynamoDB. Entrega `issued_at_utc` (`properties.meta.updated_at`).
3. **WeatherAPI (`source_3`, `weatherapi`):** `forecast.json`. Su documentación no demuestra independencia frente a GFS/ECMWF; se trata como tercer proveedor comercial. `issued_at_utc = null` (no se usa `current.last_updated_epoch`).

| Proveedor | Cuota gratuita / términos | Impacto en escenario normal (~100k/mes) | Impacto en escenario alto (1M/mes) |
| :--- | :--- | :--- | :--- |
| **Open-Meteo** | ~300.000 llamadas/mes (uso **no comercial**) | Dentro de cuota no comercial | Requiere licencia/plan comercial |
| **MET Norway** | Sin cuota fija, exige `User-Agent` y respetar `Expires` | Reducción fuerte de llamadas gracias a caché en DynamoDB | Caché absorbe consultas repetidas por coordenada |
| **WeatherAPI** | 100.000 llamadas/mes (plan Free) | Al límite o saturado sin caché | Requiere plan pago |

> **Nota de seguridad sobre secretos:** `weatherapi_api_key` está marcada como `sensitive = true` en Terraform para ocultarla en consola, pero persiste en `terraform.tfstate` y archivos `.tfplan`. Nunca compartirlos ni subirlos a Git; en producción se recomienda migrar a SSM Parameter Store (`SecureString`) o Secrets Manager.

---

## 5. Matriz de seguridad IAM (Mínimo Privilegio)

No se utilizan comodines `Action: "*"` ni `Resource: "*"`. Cada Lambda tiene su propio rol y Log Group explícito:

| Rol IAM | Acciones permitidas | Recurso exacto |
| :--- | :--- | :--- |
| `wc-{env}-consulta-role` | `s3:PutObject` | `arn:aws:s3:::{bucket}/raw/*` |
| `wc-{env}-consulta-role` | `dynamodb:GetItem`, `dynamodb:PutItem` | `arn:aws:dynamodb:{region}:{account}:table/{table}` |
| `wc-{env}-consulta-role` | `logs:CreateLogGroup` | `arn:aws:logs:{region}:{account}:log-group:/aws/lambda/wc-{env}-consulta` |
| `wc-{env}-consulta-role` | `logs:CreateLogStream`, `logs:PutLogEvents` | `arn:aws:logs:{region}:{account}:log-group:/aws/lambda/wc-{env}-consulta:*` |
| `wc-{env}-reporte-role` | `dynamodb:Query` | `arn:aws:dynamodb:{region}:{account}:table/{table}` |
| `wc-{env}-reporte-role` | `s3:PutObject` | `arn:aws:s3:::{bucket}/reports/*` |
| `wc-{env}-reporte-role` | `logs:CreateLogGroup` | `arn:aws:logs:{region}:{account}:log-group:/aws/lambda/wc-{env}-reporte` |
| `wc-{env}-reporte-role` | `logs:CreateLogStream`, `logs:PutLogEvents` | `arn:aws:logs:{region}:{account}:log-group:/aws/lambda/wc-{env}-reporte:*` |

Ambas rutas en API Gateway HTTP API (`POST /consultas` y `GET /reportes`) exigen `authorization_type = "AWS_IAM"`.

---

## 6. Casos de prueba (Fixtures)

| Caso | Archivo | Temperaturas (°C) | Mediana esperada | Rango esperado | Cumple umbral `<= 3 °C` |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **A** | `fixtures/case_a.json` | `18.0, 20.0, 21.0` | `20.0 °C` | `3.0 °C` | Sí (`true`) |
| **B** | `fixtures/case_b.json` | `18.0, 19.0, 20.0` | `19.0 °C` | `2.0 °C` | Sí (`true`) |
| **C** | `fixtures/case_c.json` | `16.0, 20.0, 25.0` | `20.0 °C` | `9.0 °C` | No (`false`) |
