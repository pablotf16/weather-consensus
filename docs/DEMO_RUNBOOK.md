# Guion de demo local (MiniStack)

Secuencia corta para la presentación: laboratorio, Terraform, evidencia A/B/C,
reporte y portal. Todos los comandos se ejecutan **desde la raíz del repositorio**.

> Regla de oro: la demo oficial usa `weather_adapter = "fixture"`. No necesita
> clave de WeatherAPI ni conexión a proveedores reales. Si el adaptador es
> `providers`, `scripts/demo_local.py` aborta antes de escribir datos.

---

## 0. Preparación (una sola vez, antes de la presentación)

```bash
# Dependencias de Python
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
```

El resto de comandos de esta guía suponen el entorno virtual activo. Si no lo
activas, usa `.venv/bin/python` en lugar de `python`.

### Laboratorio MiniStack

```bash
# Docker o Podman; usa el que tengas instalado
docker run -d \
  --name wc-ministack \
  -p 127.0.0.1:4566:4566 \
  -e PERSIST_STATE=1 -e S3_PERSIST=1 \
  -e STATE_DIR=/data/state -e S3_DATA_DIR=/data/s3 \
  -e AWS_ACCESS_KEY_ID=test -e AWS_SECRET_ACCESS_KEY=test \
  -e AWS_DEFAULT_REGION=us-east-1 \
  -v wc-ministack-data:/data \
  docker.io/ministackorg/ministack:1.6.0

# Si el contenedor ya existe:
docker start wc-ministack

# Salud del emulador (debe responder 200)
curl -s http://127.0.0.1:4566/_ministack/health
```

Si tu curso entrega `local_lab/iniciar.sh`, ejecútalo en lugar del bloque
anterior. En ambos casos, el puerto **4566** debe quedar escuchando.

### Terraform y adaptador

```bash
terraform -chdir=infra/envs/local init
terraform -chdir=infra/envs/local validate

# No crees terraform.tfvars salvo que necesites cambiar algo.
# Sin tfvars, el valor por defecto ya es fixture.
grep -n weather_adapter infra/envs/local/terraform.tfvars 2>/dev/null \
  || echo "sin tfvars: weather_adapter=fixture"
```

---

## 1. Durante la presentación, en este orden

### Paso 1 — Confirmar que el laboratorio está arriba

```bash
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:4566/_ministack/health
```

Debe imprimir `200`. Si falla, arranca el contenedor antes de continuar.

### Paso 2 — Plan y apply frescos

**No reutilices un `demo.tfplan` de un ensayo anterior.** Genéralo ahora:

```bash
terraform -chdir=infra/envs/local plan -out=demo.tfplan
terraform -chdir=infra/envs/local apply demo.tfplan
```

Qué esperar:

- `Plan: 0 to add, 1 to change, 0 to destroy` si solo cambia el adaptador de la
  Lambda, o `No changes` si ya estaba todo aplicado.
- Debe aparecer el output `weather_adapter = "fixture"`.
- Si el plan intenta **crear** `wc-data-local` y el bucket ya existe, el plan es
  viejo o el state no corresponde: no lo apliques, vuelve a generarlo.

> El portal guarda en memoria el `api_endpoint` al arrancar. Por eso el portal
> se levanta **después** del `apply` (paso 6), no antes.

### Paso 3 — Preflight sin escribir datos

```bash
python scripts/demo_local.py --check
```

Debe terminar con:

```text
Preflight OK: adapter=fixture, S3=wc-data-local, DynamoDB=wc-results, ...
Preflight completado; no se escribieron datos.
```

Este paso comprueba Terraform, MiniStack, Lambda, bucket, tabla y API. Es la
mejor forma de detectar un laboratorio desincronizado antes de la exposición.

### Paso 4 — Demo A/B/C y evidencia

```bash
python scripts/demo_local.py
python -m json.tool evidencias/demo_local.json
```

Debe terminar con:

```text
OK: casos A/B/C, almacenamiento S3/DynamoDB, reporte, cobertura parcial y error 503.
```

La demo elige sola una ventana de **tres días vacíos a partir de mañana**, así
que no choca con la consulta inicial del portal (que usa la fecha de hoy).
Cada ensayo consume una ventana; la presentación usará la siguiente.

Del JSON, anota el valor real de `dia_base`. **No hardcodees la fecha en las
diapositivas**: cambia en cada ejecución.

### Paso 5 — Reporte agregado del día de la demo

```bash
DIA=$(python -c "import json;print(json.load(open('evidencias/demo_local.json'))['dia_base'])")
echo "Día de la demo: $DIA"
python scripts/test_flow.py --env local --report --day "$DIA" --expect-abc-report
```

Debe mostrar `HTTP Status : 200`, `count: 3`, `avg_range_c: 4.67`,
`within_3c_ratio: 0.6667` y `[OK] S3 report exists`.

### Paso 6 — Portal

```bash
python frontend/server.py --env local --port 8088
```

Abre `http://127.0.0.1:8088` en el navegador. La consulta inicial usa la fecha y
hora actuales; es normal que cree un registro de hoy. Después, en el selector
de fecha del reporte, elige el `dia_base` del JSON.

- El selector de fecha solo hace `GET /api/reportes`; **no crea consultas**.
- El portal debe haberse lanzado desde el mismo repositorio corregido.
- Si cambiaste Terraform después de abrir el portal, ciérralo y vuelve a
  lanzarlo para que refresque el `api_endpoint`.

---

## 2. Valores esperados (fixtures)

| Caso | Mediana | Rango | Fuentes válidas |
|---|---:|---:|---:|
| A | 20 °C | 3 °C | 3 |
| B | 19 °C | 2 °C | 3 |
| C | 20 °C | 9 °C | 3 |

Reporte A/B/C: `count=3`, `avg_range_c=4.67`, `within_3c_count=2`,
`within_3c_ratio=0.6667`.

La demo también verifica:

- cobertura parcial con una fuente caída: HTTP 200 y `partial_coverage=true`;
- consenso insuficiente con dos fuentes caídas: HTTP 503,
  `error=INSUFFICIENT_SOURCES` y `request_id`;
- que una consulta fallida no deje un registro válido en el reporte.

---

## 3. Cómo evitar los fallos más comunes

| Síntoma | Causa | Solución |
|---|---|---|
| `ModuleNotFoundError: boto3` | Usaste el Python del sistema | `source .venv/bin/activate` y repite |
| `Connection refused` en 4566 | MiniStack detenido | `docker start wc-ministack` |
| `Preflight` dice que falta el bucket o la tabla | Laboratorio recreado con state viejo | Recrea la infraestructura (ver abajo) |
| `WEATHER_ADAPTER=providers` | tfvars o state con otro adaptador | Pon `weather_adapter = "fixture"` y aplica |
| El plan quiere crear un bucket existente | Plan viejo o state desincronizado | Regenera el plan; no apliques el archivo viejo |
| `Address already in use` en 8088 | Portal anterior sigue vivo | `ss -ltnp \| grep 8088`, detén ese PID o usa `--port 8089` |
| El portal muestra otro endpoint | Arrancó antes del `apply` | Reinicia el portal después del `apply` |
| El reporte del portal sale vacío | Elegiste otra fecha | Usa el `dia_base` exacto del JSON |
| `--persistencia` falla | Contenedor sin `S3_PERSIST=1` | No lo uses en la demo; reinicia con persistencia si lo necesitas |

### Si el laboratorio perdió los recursos

Terraform puede decir `No changes` y la API devolver 404/502 porque el state
recuerda recursos que MiniStack ya no tiene. `--check` lo detecta. Para
reconstruir, con el laboratorio vacío o recién creado:

```bash
cd infra/envs/local
mv terraform.tfstate terraform.tfstate.bak.$(date +%s)
cd -
terraform -chdir=infra/envs/local init
terraform -chdir=infra/envs/local apply -auto-approve
```

Si el laboratorio **no** está vacío, no borres el state a ciegas: usa
`terraform destroy` y luego `apply`, o elimina solo los recursos huérfanos con
`terraform state rm`. Revisa el plan antes de confirmar.

---

## 4. Guion mínimo para pegar en la presentación

```bash
# Terminal única, desde la raíz del repo
source .venv/bin/activate

# 1. Laboratorio
docker start wc-ministack
curl -s http://127.0.0.1:4566/_ministack/health

# 2. Infraestructura
terraform -chdir=infra/envs/local init
terraform -chdir=infra/envs/local plan -out=demo.tfplan
terraform -chdir=infra/envs/local apply demo.tfplan

# 3. Preflight y demo
python scripts/demo_local.py --check
python scripts/demo_local.py
python -m json.tool evidencias/demo_local.json

# 4. Reporte
DIA=$(python -c "import json;print(json.load(open('evidencias/demo_local.json'))['dia_base'])")
python scripts/test_flow.py --env local --report --day "$DIA" --expect-abc-report

# 5. Portal (en otra terminal si quieres mantener esta libre)
python frontend/server.py --env local --port 8088
```
