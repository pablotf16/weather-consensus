"""Prueba real contra MiniStack: API, Lambda, S3, DynamoDB y persistencia.

Los endpoints y las credenciales se restringen al emulador local. No despliega
infraestructura ni modifica el código del repositorio.
"""
import argparse
from datetime import datetime, timezone, timedelta
import importlib.util
import json
import math
import os
import shutil
from pathlib import Path
import subprocess
from urllib.parse import urlparse

import boto3
from botocore.config import Config

REPO = Path(__file__).resolve().parents[1]


def local_environment():
    # These credentials are deliberately fictitious and only used against localhost.
    os.environ.update(AWS_ACCESS_KEY_ID="test", AWS_SECRET_ACCESS_KEY="test",
                      AWS_REGION="us-east-1", AWS_DEFAULT_REGION="us-east-1",
                      AWS_EC2_METADATA_DISABLED="true", CHECKPOINT_DISABLE="1",
                      AWS_ENDPOINT_URL="http://127.0.0.1:4566")
    for name in ("AWS_SESSION_TOKEN", "AWS_SECURITY_TOKEN", "AWS_PROFILE", "AWS_DEFAULT_PROFILE"):
        os.environ.pop(name, None)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Demo reproducible solo en MiniStack local (modo fixture).")
    parser.add_argument("--persistencia", action="store_true",
                        help="Revisar la evidencia existente después de reiniciar MiniStack manualmente")
    parser.add_argument("--output", type=Path, default=REPO / "evidencias/demo_local.json",
                        help="Archivo JSON de evidencia (también se lee con --persistencia)")
    return parser.parse_args(argv)


def local_api_endpoint(value):
    parsed = urlparse(value)
    host = parsed.hostname or ""
    require(parsed.scheme == "http" and parsed.port == 4566
            and not parsed.username and not parsed.password
            and not parsed.query and not parsed.fragment
            and (host in {"localhost", "127.0.0.1"} or host.endswith(".execute-api.localhost")),
            f"Se rechaza un endpoint fuera de MiniStack local: {value}")
    return value.rstrip("/")


def source_revision():
    try:
        commit = subprocess.check_output(["git", "-C", str(REPO), "rev-parse", "HEAD"],
                                         text=True, stderr=subprocess.DEVNULL).strip()
        dirty = bool(subprocess.check_output(["git", "-C", str(REPO), "status", "--porcelain"], text=True))
        return {"commit_base": commit, "cambios_locales": dirty}
    except (OSError, subprocess.CalledProcessError):
        return {"commit_base": None, "cambios_locales": None}


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def outputs():
    terraform = os.environ.get("TF_BIN") or shutil.which("terraform")
    if not terraform:
        raise RuntimeError("Terraform no está en PATH; instala Terraform o define TF_BIN=/ruta/terraform")
    raw = subprocess.check_output([
        terraform,
        f"-chdir={REPO / 'infra/envs/local'}", "output", "-json"], text=True)
    return {k: v["value"] for k, v in json.loads(raw).items()}


def main():
    args = parse_args()
    local_environment()
    evidence = args.output.expanduser().resolve()
    evidence.parent.mkdir(parents=True, exist_ok=True)
    if args.persistencia and not evidence.is_file():
        raise SystemExit(
            f"No se encontró la evidencia en {evidence}; ejecuta primero la demo sin --persistencia.")
    out = outputs()
    api = local_api_endpoint(out["api_endpoint"])
    spec = importlib.util.spec_from_file_location("wc_flow", REPO / "scripts/test_flow.py")
    flow = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(flow)
    s3 = boto3.client("s3", endpoint_url="http://127.0.0.1:4566",
                      config=Config(s3={"addressing_style": "path"},
                                    connect_timeout=3, read_timeout=10,
                                    retries={"max_attempts": 1}))
    ddb = boto3.client("dynamodb", endpoint_url="http://127.0.0.1:4566",
                       config=Config(connect_timeout=3, read_timeout=10,
                                     retries={"max_attempts": 1}))

    def request(method, path, body=None, expected=200):
        status, payload, latency = flow.signed_request(
            method, api + path, "local", "us-east-1", body_dict=body,
            tenant_header="laboratorio")
        require(status == expected, f"{path}: esperado {expected}, recibido {status}: {payload}")
        print(f"{method} {path}: HTTP {status}, {latency} ms")
        return payload, latency

    def verify_record(payload):
        summary = payload["summary"]
        item = ddb.get_item(TableName=out["ddb_table_name"],
                            Key={"PK": {"S": summary["PK"]}, "SK": {"S": summary["SK"]}},
                            ConsistentRead=True).get("Item")
        require(item is not None, "Falta el resumen en DynamoDB")
        raw = json.loads(s3.get_object(Bucket=out["s3_bucket_name"],
                                      Key=payload["s3_raw_key"])["Body"].read())
        require(raw["request_id"] == payload["request_id"], "ID S3 no coincide")
        require(float(item["median_c"]["N"]) == summary["median_c"], "Mediana DDB no coincide")
        require(float(item["range_c"]["N"]) == summary["range_c"], "Rango DDB no coincide")

    if args.persistencia:
        saved = json.loads(evidence.read_text())
        for record in saved["consultas"]:
            verify_record(record)
        report, _ = request("GET", f"/reportes?day={saved['dia_base']}")
        require(report["count"] == 3 and math.isclose(report["avg_range_c"], 4.67, abs_tol=1e-6),
                f"Reporte después del reinicio incorrecto: {report}")
        saved["persistencia_tras_reinicio"] = True
        saved["fecha_verificacion_persistencia_utc"] = datetime.now(timezone.utc).isoformat()
        evidence.write_text(json.dumps(saved, indent=2, ensure_ascii=False))
        print("OK: API, código Lambda, objetos S3 y registros DynamoDB sobreviven al reinicio.")
        return

    base = datetime.now(timezone.utc).date()
    for offset in range(0, 90, 3):
        day = (base + timedelta(days=offset)).isoformat()
        empty = True
        for delta in range(3):
            candidate = (base + timedelta(days=offset + delta)).isoformat()
            existing, _ = request("GET", f"/reportes?day={candidate}")
            if existing["count"] != 0:
                empty = False
                break
        if empty:
            break
    else:
        raise RuntimeError("No se encontró una partición vacía para aislar la prueba")
    results = {"codigo": source_revision(),
               "fecha_utc": datetime.now(timezone.utc).isoformat(), "api_endpoint": api,
               "dia_base": day, "consultas": [], "latencias_ms": {},
               "datos": "fixtures sintéticos; no son consultas meteorológicas reales"}
    for case, median, spread in [("A", 20, 3), ("B", 19, 2), ("C", 20, 9)]:
        payload, latency = request("POST", "/consultas", {"case": case, "day": day})
        require(payload.get("raw", {}).get("adapter") == "fixture", "La demo requiere weather_adapter=fixture")
        require(payload["summary"]["median_c"] == median, f"Mediana incorrecta caso {case}")
        require(payload["summary"]["range_c"] == spread, f"Rango incorrecto caso {case}")
        require(payload["summary"]["sources_valid"] == 3, "Faltan fuentes")
        verify_record(payload)
        results["consultas"].append(payload)
        results["latencias_ms"][case] = latency
    report, latency = request("GET", f"/reportes?day={day}")
    require(report["count"] == 3, f"Se esperaba 3 registros: {report}")
    require(report["count"] == 3
            and math.isclose(report["avg_range_c"], 4.67, abs_tol=1e-6)
            and math.isclose(report["within_3c_ratio"], 0.6667, abs_tol=1e-6),
            f"Agregados incorrectos: {report}")
    stored = json.loads(s3.get_object(Bucket=out["s3_bucket_name"],
                                     Key=report["s3_report_key"])["Body"].read())
    require(stored == report, "El reporte guardado difiere de la respuesta")
    results["reporte"] = report
    partial_day = (datetime.fromisoformat(day).date() + timedelta(days=1)).isoformat()
    payload, _ = request("POST", "/consultas", {"case": "A", "day": partial_day,
                                                "fail_sources": "source_1"})
    require(payload["summary"]["sources_valid"] == 2 and payload["summary"]["partial_coverage"],
            "La respuesta no declara cobertura parcial")
    verify_record(payload)
    results["cobertura_parcial"] = payload["summary"]
    failed_day = (datetime.fromisoformat(day).date() + timedelta(days=2)).isoformat()
    payload, _ = request("POST", "/consultas", {"case": "A", "day": failed_day,
                                                "fail_sources": "source_1,source_2"}, expected=503)
    require(payload["error"] == "INSUFFICIENT_SOURCES", "Error inesperado")
    require("request_id" in payload, "Falta trazabilidad del fallo")
    failed_report, _ = request("GET", f"/reportes?day={failed_day}")
    require(failed_report["count"] == 0, "Una consulta fallida dejó un resultado válido")
    results["cobertura_insuficiente"] = payload
    results["persistencia_tras_reinicio"] = False
    evidence.write_text(json.dumps(results, indent=2, ensure_ascii=False))
    print(f"OK: casos A/B/C, almacenamiento S3/DynamoDB, reporte, cobertura parcial y error 503. Evidencia: {evidence}")


if __name__ == "__main__":
    main()
