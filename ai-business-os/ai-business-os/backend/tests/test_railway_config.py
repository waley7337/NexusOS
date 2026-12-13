"""Guards the Railway deployment contract in railway.toml against drift."""
import re
import tomllib
from pathlib import Path

from app.main import app

BACKEND = Path(__file__).resolve().parents[1]
CFG = tomllib.loads((BACKEND / "railway.toml").read_text())


def test_builds_from_dockerfile():
    assert CFG["build"]["builder"] == "DOCKERFILE"
    assert (BACKEND / "Dockerfile").is_file()


def test_start_command_binds_all_interfaces_on_port_via_shell():
    cmd = CFG["deploy"]["startCommand"]
    assert cmd.startswith("/bin/sh -c ")  # exec form would not expand $PORT
    assert "--host 0.0.0.0" in cmd
    assert re.search(r"--port \$\{?PORT", cmd)
    assert "--no-proxy-headers" in cmd  # IP trust only via app/core/client_ip.py
    assert "--proxy-headers " not in cmd and "forwarded-allow-ips" not in cmd


def test_healthcheck_path_is_the_liveness_route():
    path = CFG["deploy"]["healthcheckPath"]
    routes = {getattr(r, "path", None) for r in app.routes}
    assert path in routes
    assert path.endswith("/health")  # liveness, not /ready


def test_predeploy_runs_migrations():
    cmd = CFG["deploy"]["preDeployCommand"]
    assert cmd == ["/app/bin/predeploy"]
    script = (BACKEND / "bin" / "predeploy").read_text()
    assert "alembic upgrade head" in script
    assert "set -eu" in script
    assert "DATABASE_URL" not in script.replace("Never prints DATABASE_URL", "")
    assert (BACKEND / "bin" / "predeploy").stat().st_mode & 0o111


def test_restart_policy():
    assert CFG["deploy"]["restartPolicyType"] == "ON_FAILURE"
    assert CFG["deploy"]["restartPolicyMaxRetries"] >= 1
