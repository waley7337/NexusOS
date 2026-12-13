"""Run inside the backend image with this directory mounted at /sec001:
docker run --rm -v $PWD:/sec001 -e DATABASE_URL=postgresql://x:x@localhost/x \
  -e SECRET_KEY=diag-test-secret-key-0123456789abcdef nexusos-backend:railway-test \
  sh -c 'cd /app && python -m pytest -q -p no:cacheprovider /sec001/test_proxy_diagnostics.py'
"""
import importlib.util

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.core.config import settings

spec = importlib.util.spec_from_file_location("proxy_diagnostics", "/sec001/proxy_diagnostics.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
app = FastAPI()
app.include_router(mod.router)
c = TestClient(app)
TOKEN = "t" * 40
URL = "/internal/proxy-diagnostics"


def test_disabled_by_default_is_404(monkeypatch):
    monkeypatch.setattr(settings, "PROXY_DIAGNOSTICS_ENABLED", False)
    monkeypatch.setattr(settings, "PROXY_DIAGNOSTICS_TOKEN", SecretStr(TOKEN))
    assert c.get(URL, headers={"x-diagnostics-token": TOKEN}).status_code == 404


def test_enabled_requires_exact_token(monkeypatch):
    monkeypatch.setattr(settings, "PROXY_DIAGNOSTICS_ENABLED", True)
    monkeypatch.setattr(settings, "PROXY_DIAGNOSTICS_TOKEN", SecretStr(TOKEN))
    assert c.get(URL).status_code == 404
    assert c.get(URL, headers={"x-diagnostics-token": TOKEN[:-1]}).status_code == 404
    assert c.get(URL + "?token=" + TOKEN).status_code == 404


def test_short_token_refused(monkeypatch):
    monkeypatch.setattr(settings, "PROXY_DIAGNOSTICS_ENABLED", True)
    monkeypatch.setattr(settings, "PROXY_DIAGNOSTICS_TOKEN", SecretStr("short"))
    assert c.get(URL, headers={"x-diagnostics-token": "short"}).status_code == 404


def test_reports_headers_and_classifies(monkeypatch):
    monkeypatch.setattr(settings, "PROXY_DIAGNOSTICS_ENABLED", True)
    monkeypatch.setattr(settings, "PROXY_DIAGNOSTICS_TOKEN", SecretStr(TOKEN))
    r = c.get(URL, headers={"x-diagnostics-token": TOKEN, "X-Forwarded-For": "203.0.113.9, 100.64.1.2",
                            "X-Real-IP": "203.0.113.9", "X-Envoy-External-Address": "203.0.113.9"})
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    body = r.json()
    assert body["x_forwarded_for_hops"][1]["in"] == ["cgnat_100.64.0.0/10"]
    assert body["x_real_ip"]["value"] == "203.0.113.9"
    assert body["other_header_names"] == ["x-envoy-external-address"]
    assert TOKEN not in r.text
