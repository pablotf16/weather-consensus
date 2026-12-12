#!/usr/bin/env python3
"""Local HTTP server and AWS SigV4 BFF proxy for the WeatherConsensus Operational Dashboard.

Serves the static control-room UI from ``frontend/static`` and signs browser requests
against API Gateway HTTP API (``AWS_IAM``) in either MiniStack (``local``) or AWS (``aws``),
without modifying Lambda handlers or relaxing IAM authorization.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
from pathlib import Path
import sys
from typing import Any
import urllib.error
import urllib.parse

ROOT_DIR = Path(__file__).resolve().parents[1]
STATIC_DIR = Path(__file__).resolve().parent / "static"
MAX_BODY_BYTES = 65_536

if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from scripts import test_flow  # noqa: E402


@dataclass
class ProxySettings:
    """Runtime configuration for the local dashboard SigV4 proxy."""

    env: str = "local"
    region: str = "us-east-1"
    api_endpoint_override: str = ""
    bucket_override: str = ""
    table_override: str = ""
    _cached_tf: dict[str, Any] | None = None

    def resolve_targets(self, *, refresh: bool = False) -> dict[str, str]:
        if self._cached_tf is None or refresh or not self._effective_endpoint():
            self._cached_tf = test_flow._read_terraform_outputs(self.env)
        tf = self._cached_tf or {}
        api_endpoint = (
            self.api_endpoint_override or str(tf.get("api_endpoint") or "")
        ).rstrip("/")
        bucket = (
            self.bucket_override
            or str(tf.get("s3_bucket_name") or "")
            or ("wc-data-local" if self.env == "local" else "")
        )
        table = (
            self.table_override
            or str(tf.get("ddb_table_name") or "")
            or "wc-results"
        )
        return {
            "env": self.env,
            "region": self.region,
            "api_endpoint": api_endpoint,
            "s3_bucket_name": bucket,
            "ddb_table_name": table,
            "auth_mode": "AWS_IAM · SigV4 (execute-api)",
        }

    def _effective_endpoint(self) -> str:
        if self.api_endpoint_override:
            return self.api_endpoint_override.rstrip("/")
        if self._cached_tf:
            return str(self._cached_tf.get("api_endpoint") or "").rstrip("/")
        return ""


def execute_consulta_proxy(
    settings: ProxySettings,
    request_body: dict[str, Any],
) -> tuple[int, dict[str, Any]]:
    """Sign and forward POST /consultas via SigV4, returning HTTP status and JSON envelope."""
    targets = settings.resolve_targets()
    api_endpoint = targets["api_endpoint"]
    if not api_endpoint:
        return HTTPStatus.SERVICE_UNAVAILABLE, {
            "ok": False,
            "error": "API_ENDPOINT_UNRESOLVED",
            "cause": (
                f"No se pudo resolver api_endpoint para env='{settings.env}'. "
                "Despliega Terraform primero o inicia el servidor con --api-endpoint."
            ),
        }

    if "payload" in request_body and isinstance(request_body["payload"], dict):
        payload = dict(request_body["payload"])
        tenant_raw = request_body.get("tenant")
    else:
        payload = dict(request_body)
        tenant_raw = payload.pop("_tenant", None)

    tenant = str(tenant_raw).strip() if isinstance(tenant_raw, str) and tenant_raw.strip() else None
    url = f"{api_endpoint}/consultas"

    try:
        status, upstream_body, latency_ms = test_flow.signed_request(
            method="POST",
            url=url,
            env=settings.env,
            region=settings.region,
            body_dict=payload,
            tenant_header=tenant,
        )
    except (urllib.error.URLError, TimeoutError, OSError, RuntimeError) as exc:
        return HTTPStatus.BAD_GATEWAY, {
            "ok": False,
            "error": "UPSTREAM_UNREACHABLE",
            "cause": str(exc),
            "endpoint": url,
        }

    summary = upstream_body.get("summary") if isinstance(upstream_body, dict) else None
    summary_bytes = (
        len(json.dumps(summary).encode("utf-8")) if isinstance(summary, dict) else None
    )

    return HTTPStatus.OK, {
        "ok": 200 <= status < 300,
        "upstream_status": status,
        "latency_ms": latency_ms,
        "endpoint": url,
        "request_payload": payload,
        "tenant_header": tenant,
        "summary_bytes": summary_bytes,
        "data": upstream_body,
    }


def execute_reporte_proxy(
    settings: ProxySettings,
    query_params: dict[str, list[str]],
) -> tuple[int, dict[str, Any]]:
    """Sign and forward GET /reportes via SigV4, returning HTTP status and JSON envelope."""
    targets = settings.resolve_targets()
    api_endpoint = targets["api_endpoint"]
    if not api_endpoint:
        return HTTPStatus.SERVICE_UNAVAILABLE, {
            "ok": False,
            "error": "API_ENDPOINT_UNRESOLVED",
            "cause": (
                f"No se pudo resolver api_endpoint para env='{settings.env}'. "
                "Despliega Terraform primero o inicia el servidor con --api-endpoint."
            ),
        }

    day = (query_params.get("day") or [""])[0].strip()
    tenant_raw = (query_params.get("tenant") or [""])[0].strip()
    tenant = tenant_raw or None

    url = f"{api_endpoint}/reportes"
    if day:
        url = f"{url}?{urllib.parse.urlencode({'day': day})}"

    try:
        status, upstream_body, latency_ms = test_flow.signed_request(
            method="GET",
            url=url,
            env=settings.env,
            region=settings.region,
            tenant_header=tenant,
        )
    except (urllib.error.URLError, TimeoutError, OSError, RuntimeError) as exc:
        return HTTPStatus.BAD_GATEWAY, {
            "ok": False,
            "error": "UPSTREAM_UNREACHABLE",
            "cause": str(exc),
            "endpoint": url,
        }

    return HTTPStatus.OK, {
        "ok": 200 <= status < 300,
        "upstream_status": status,
        "latency_ms": latency_ms,
        "endpoint": url,
        "tenant_header": tenant,
        "data": upstream_body,
    }


def resolve_static_asset(request_path: str) -> Path | None:
    """Safely map a URL path to a file inside STATIC_DIR, preventing path traversal."""
    clean_path = request_path.split("?", 1)[0].split("#", 1)[0]
    relative = "index.html" if clean_path in ("", "/") else clean_path.lstrip("/")
    candidate = (STATIC_DIR / relative).resolve()
    static_root = STATIC_DIR.resolve()
    if not candidate.is_relative_to(static_root) or not candidate.is_file():
        return None
    return candidate


def _allowed_hostnames(bound_host: str) -> set[str]:
    """Return lowercase hostnames accepted for the server's bound interface."""
    normalized = (bound_host or "").strip("[]").lower()
    if normalized in ("127.0.0.1", "localhost", "::1", ""):
        return {"127.0.0.1", "localhost", "::1"}
    return {normalized}


def _parse_host_header(raw_host: str) -> tuple[str, int] | None:
    """Parse an HTTP Host header into (lowercase_hostname, port)."""
    host_str = raw_host.strip()
    if not host_str or any(ch.isspace() for ch in host_str) or "/" in host_str or "@" in host_str:
        return None
    try:
        parsed = urllib.parse.urlsplit(f"http://{host_str}")
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        return None
    if not hostname:
        return None
    return hostname.lower(), (port if port is not None else 80)


def _validate_local_request(
    handler: BaseHTTPRequestHandler, *, require_json: bool
) -> tuple[int, dict[str, Any]] | None:
    """Validate Host, Origin/Referer, Sec-Fetch-Site, and Content-Type before proxying."""
    server_addr = getattr(handler.server, "server_address", ("127.0.0.1", 8080))
    bound_host = str(server_addr[0])
    bound_port = int(server_addr[1])
    allowed = _allowed_hostnames(bound_host)

    host_header = handler.headers.get("Host") or ""
    parsed_host = _parse_host_header(host_header)
    if parsed_host is None or parsed_host[0] not in allowed or parsed_host[1] != bound_port:
        return HTTPStatus.FORBIDDEN, {
            "ok": False,
            "error": "FORBIDDEN_HOST",
            "cause": "Untrusted Host header",
        }

    origin_header = handler.headers.get("Origin")
    if origin_header is not None:
        try:
            parsed_origin = urllib.parse.urlsplit(origin_header.strip())
            origin_host = parsed_origin.hostname.lower() if parsed_origin.hostname else ""
            origin_port = parsed_origin.port if parsed_origin.port is not None else 80
        except ValueError:
            parsed_origin = None
            origin_host = ""
            origin_port = -1
        if (
            parsed_origin is None
            or parsed_origin.scheme != "http"
            or origin_host not in allowed
            or origin_port != bound_port
            or parsed_origin.path not in ("", "/")
            or parsed_origin.query
            or parsed_origin.fragment
        ):
            return HTTPStatus.FORBIDDEN, {
                "ok": False,
                "error": "FORBIDDEN_ORIGIN",
                "cause": "Cross-origin request rejected",
            }

    fetch_site = handler.headers.get("Sec-Fetch-Site")
    if fetch_site is not None and fetch_site.strip().lower() not in ("same-origin", "none"):
        return HTTPStatus.FORBIDDEN, {
            "ok": False,
            "error": "FORBIDDEN_FETCH_SITE",
            "cause": "Cross-site fetch rejected",
        }

    referer_header = handler.headers.get("Referer")
    if origin_header is None and referer_header is not None:
        try:
            parsed_ref = urllib.parse.urlsplit(referer_header.strip())
            ref_host = parsed_ref.hostname.lower() if parsed_ref.hostname else ""
            ref_port = parsed_ref.port if parsed_ref.port is not None else 80
        except ValueError:
            parsed_ref = None
            ref_host = ""
            ref_port = -1
        if (
            parsed_ref is None
            or parsed_ref.scheme != "http"
            or ref_host not in allowed
            or ref_port != bound_port
        ):
            return HTTPStatus.FORBIDDEN, {
                "ok": False,
                "error": "FORBIDDEN_ORIGIN",
                "cause": "Cross-origin Referer rejected",
            }

    if require_json:
        raw_ct = handler.headers.get("Content-Type") or ""
        media_type = raw_ct.split(";", 1)[0].strip().lower()
        if media_type != "application/json":
            return HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {
                "ok": False,
                "error": "UNSUPPORTED_MEDIA_TYPE",
                "cause": "Content-Type must be application/json",
            }

    return None


def make_handler(settings: ProxySettings) -> type[BaseHTTPRequestHandler]:
    """Build an HTTP handler bound to the provided ProxySettings."""

    class DashboardRequestHandler(BaseHTTPRequestHandler):
        server_version = "WeatherConsensusDashboard/1.0"

        def log_message(self, fmt: str, *args: Any) -> None:
            sys.stderr.write(
                f"[{datetime.now(timezone.utc).strftime('%H:%M:%S')} UTC] "
                f"{self.address_string()} - {fmt % args}\n"
            )

        def _send_json(self, status: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlsplit(self.path)
            if parsed.path == "/api/config":
                rejection = _validate_local_request(self, require_json=False)
                if rejection is not None:
                    self._send_json(*rejection)
                    return
                refresh = urllib.parse.parse_qs(parsed.query).get("refresh") == ["1"]
                info = settings.resolve_targets(refresh=refresh)
                info["server_time_utc"] = datetime.now(timezone.utc).isoformat()
                self._send_json(HTTPStatus.OK, info)
                return

            if parsed.path == "/api/reportes":
                rejection = _validate_local_request(self, require_json=False)
                if rejection is not None:
                    self._send_json(*rejection)
                    return
                params = urllib.parse.parse_qs(parsed.query)
                status, envelope = execute_reporte_proxy(settings, params)
                self._send_json(status, envelope)
                return

            if parsed.path.startswith("/api/"):
                self._send_json(
                    HTTPStatus.NOT_FOUND,
                    {"ok": False, "error": "NOT_FOUND", "cause": f"Unknown route {parsed.path}"},
                )
                return

            asset = resolve_static_asset(parsed.path)
            if asset is None:
                self._send_json(
                    HTTPStatus.NOT_FOUND,
                    {"ok": False, "error": "NOT_FOUND", "cause": "Static asset not found"},
                )
                return

            content = asset.read_bytes()
            mime_type, _ = mimetypes.guess_type(str(asset))
            if asset.suffix == ".js":
                content_type = "application/javascript; charset=utf-8"
            elif asset.suffix in (".html", ".css", ".svg", ".json"):
                content_type = f"{mime_type or 'text/plain'}; charset=utf-8"
            else:
                content_type = mime_type or "application/octet-stream"

            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(content)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlsplit(self.path)
            if parsed.path != "/api/consultas":
                self._send_json(
                    HTTPStatus.NOT_FOUND,
                    {"ok": False, "error": "NOT_FOUND", "cause": f"Unknown route {parsed.path}"},
                )
                return

            rejection = _validate_local_request(self, require_json=True)
            if rejection is not None:
                self._send_json(*rejection)
                return

            try:
                content_length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": "INVALID_CONTENT_LENGTH", "cause": "Invalid Content-Length"},
                )
                return

            if content_length < 0 or content_length > MAX_BODY_BYTES:
                self._send_json(
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                    {
                        "ok": False,
                        "error": "PAYLOAD_TOO_LARGE",
                        "cause": f"Body exceeds {MAX_BODY_BYTES} bytes",
                    },
                )
                return

            raw_bytes = self.rfile.read(content_length) if content_length > 0 else b"{}"
            try:
                parsed_body = json.loads(raw_bytes.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": "INVALID_JSON", "cause": str(exc)},
                )
                return

            if not isinstance(parsed_body, dict):
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": "INVALID_BODY", "cause": "JSON root must be an object"},
                )
                return

            status, envelope = execute_consulta_proxy(settings, parsed_body)
            self._send_json(status, envelope)

    return DashboardRequestHandler


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the WeatherConsensus Operational Control Room frontend and SigV4 proxy."
    )
    parser.add_argument(
        "--env",
        choices=("local", "aws"),
        default="local",
        help="Target backend environment (default: local MiniStack)",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8080, help="Bind port (default: 8080)")
    parser.add_argument("--region", default="us-east-1", help="AWS region (default: us-east-1)")
    parser.add_argument("--api-endpoint", default="", help="Override API Gateway base URL")
    parser.add_argument("--bucket", default="", help="Override S3 bucket name display")
    parser.add_argument("--table", default="", help="Override DynamoDB table name display")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    settings = ProxySettings(
        env=args.env,
        region=args.region,
        api_endpoint_override=args.api_endpoint,
        bucket_override=args.bucket,
        table_override=args.table,
    )
    targets = settings.resolve_targets()
    try:
        server = ThreadingHTTPServer((args.host, args.port), make_handler(settings))
    except OSError as exc:
        raise SystemExit(
            f"No se pudo escuchar en {args.host}:{args.port}: {exc}. "
            "Usa --port con otro puerto o detén el proceso que lo ocupa."
        ) from None
    url = f"http://{args.host}:{args.port}"
    print("=== WeatherConsensus · Sala de Control de Consenso ===")
    print(f"Dashboard URL : {url}")
    print(f"Environment   : {targets['env']} ({targets['region']})")
    print(f"API Endpoint  : {targets['api_endpoint'] or '(pendiente de Terraform)'}")
    print(f"Auth Mode     : {targets['auth_mode']}")
    print("Presiona Ctrl+C para detener el servidor.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nDeteniendo servidor...")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
