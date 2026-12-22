"""Security audit (Sep 26): configuration that must fail closed."""
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from shared import idempotency
from shared.runtime_env import InsecureConfigError, require_secret

ROOT = Path(__file__).resolve().parent.parent


def test_default_secret_refused_in_production(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    with pytest.raises(InsecureConfigError):
        require_secret("JWT_SECRET", "dev-jwt-secret-change-me", {"dev-jwt-secret-change-me"})
    with pytest.raises(InsecureConfigError):
        require_secret("JWT_SECRET", "", {"x"})
    require_secret("JWT_SECRET", "a-real-secret", {"dev-jwt-secret-change-me"})


def test_unset_app_env_is_production(monkeypatch):
    monkeypatch.delenv("APP_ENV", raising=False)
    with pytest.raises(InsecureConfigError):
        require_secret("JWT_SECRET", "dev-jwt-secret-change-me", {"dev-jwt-secret-change-me"})


def test_development_allows_demo_defaults(monkeypatch):
    monkeypatch.setenv("APP_ENV", "development")
    require_secret("JWT_SECRET", "dev-jwt-secret-change-me", {"dev-jwt-secret-change-me"})


def test_jwt_config_refuses_to_load_with_default_secret_in_production():
    # H3: before, a missing JWT_SECRET silently used the published default,
    # letting anyone mint admin tokens.
    env = {k: v for k, v in os.environ.items() if k != "JWT_SECRET"}
    env["APP_ENV"] = "production"
    r = subprocess.run([sys.executable, "-c", "import shared.auth.config"], cwd=ROOT, env=env,
                       capture_output=True, text=True)
    assert r.returncode != 0 and "InsecureConfigError" in r.stderr
    env["JWT_SECRET"] = "s3cret-for-this-deployment"
    r = subprocess.run([sys.executable, "-c", "import shared.auth.config"], cwd=ROOT, env=env,
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_rules_engine_secret_refused_in_production():
    env = {k: v for k, v in os.environ.items() if k != "RULES_ENGINE_INTERNAL_SECRET"}
    env["APP_ENV"] = "production"
    r = subprocess.run([sys.executable, "-c", "import shared.rules_engine"], cwd=ROOT, env=env,
                       capture_output=True, text=True)
    assert r.returncode != 0 and "RULES_ENGINE_INTERNAL_SECRET" in r.stderr
    env["RULES_ENGINE_INTERNAL_SECRET"] = "s3cret-for-this-deployment"
    r = subprocess.run([sys.executable, "-c", "import shared.rules_engine"], cwd=ROOT, env=env,
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_every_service_reading_rules_gets_the_rules_secret():
    # Only auth-service used to get it: with a real secret every other
    # service got 403 and silently ran on the code defaults.
    doc = yaml.safe_load((ROOT / "docker-compose.override.yml").read_text(encoding='utf-8', errors='ignore'))
    missing = []
    for svc, spec in doc["services"].items():
        # Workers run their service's image: "${COMPOSE_PROJECT_NAME}-<service>".
        image = (spec or {}).get("image", "")
        source = svc if (ROOT / "services" / svc).is_dir() else image.split("}-", 1)[-1]
        app = ROOT / "services" / source / "app"
        if app.is_dir() and any("rules_engine" in f.read_text(encoding='utf-8', errors='ignore') for f in app.rglob("*.py")):
            if "RULES_ENGINE_INTERNAL_SECRET" not in (spec.get("environment") or {}):
                missing.append(svc)
    assert missing == []


def test_only_the_gateway_is_published_on_all_interfaces():
    # H1/H10: Temporal, Kafka, MinIO, MLflow and the services have no auth
    # of their own on those ports — reachable only from the host.
    exposed = []
    for name in ("docker-compose.yml", "docker-compose.override.yml"):
        doc = yaml.safe_load((ROOT / name).read_text(encoding='utf-8', errors='ignore'))
        for svc, spec in (doc.get("services") or {}).items():
            for port in (spec or {}).get("ports", []) or []:
                if not str(port).startswith("127.0.0.1:"):
                    exposed.append(f"{svc}:{port}")
    assert exposed == ["nginx:8080:80"]


class _FakeRedis:
    def __init__(self):
        self.data = {}

    async def get(self, k):
        return self.data.get(k)

    async def set(self, k, v, ex=None):
        self.data[k] = v


@pytest.mark.asyncio
async def test_idempotency_keys_are_per_user():
    # M3: user B replaying user A's Idempotency-Key must not get A's response.
    redis = _FakeRedis()
    await idempotency.store_response(redis, "svc", "key-1", {"data": {"id": "alice-doc"}}, scope="alice")
    assert await idempotency.get_cached_response(redis, "svc", "key-1", scope="bob") is None
    assert await idempotency.get_cached_response(redis, "svc", "key-1", scope="alice") == {"data": {"id": "alice-doc"}}


def test_nginx_rate_limits_credentials_and_sets_csp():
    conf = (ROOT / "infra/nginx/nginx.conf").read_text(encoding='utf-8', errors='ignore')
    limited = {}
    for names, zone in re.findall(r"location ~ \^/api/auth/\(([a-z|-]+)\)\$ \{\s*limit_req zone=(\w+)", conf):
        for name in names.split("|"):
            limited[name] = zone
    for endpoint in ("login", "register", "verify-email", "reset-password", "change-password"):
        assert limited.get(endpoint) == "auth_login", endpoint
    # Endpoints that send an email get the stricter zone.
    for endpoint in ("forgot-password", "resend-verification"):
        assert limited.get(endpoint) == "auth_email", endpoint
    assert re.search(r"zone=auth_email:\S+ rate=\d+r/m", conf)
    # A throttled client gets the platform's JSON error, not nginx's HTML page.
    assert "error_page 429 = @rate_limited" in conf
    assert "Content-Security-Policy" in conf and "script-src 'self'" in conf


def _nginx_locations(conf: str) -> dict[str, str]:
    """location pattern -> its block body (nginx.conf has no nested blocks
    inside locations)."""
    return {m.group(1).strip(): m.group(2)
            for m in re.finditer(r"location\s+([^{]+)\{([^{}]*)\}", conf)}


def test_nginx_limits_every_api_call_and_the_costly_ones_harder():
    """API defence (Dec 22): a per-IP limit on all of /api/ (static files
    excluded), and stricter ones where a request costs real work: asking the
    assistant (a language-model call) and uploading (virus scan + OCR).
    nginx drops an inherited limit_req as soon as a location sets its own,
    so a location with its own zone must repeat api_general."""
    conf = (ROOT / "infra/nginx/nginx.conf").read_text(encoding='utf-8', errors='ignore')
    assert re.search(r"limit_req_zone \$binary_remote_addr zone=api_general:\S+ rate=\d+r/s", conf)
    # A regex map would reset $1 for the locations that pass it on (broke login, Dec 22).
    assert not re.search(r"map [^{]*\{[^}]*~", conf), "regex map clobbers location captures"
    assert "zone=static_files" in _nginx_locations(conf)["/"]
    server = conf.split("server {", 1)[1]
    assert re.search(r"^    limit_req zone=api_general", server, re.M), "server-level default limit missing"
    assert "limit_conn per_ip" in server and "server_tokens off" in conf
    for loc, body in _nginx_locations(conf).items():
        if "/api/" in loc and "limit_req" in body:
            assert "zone=api_general" in body, f"{loc} sets its own limit and drops the general one"
    locs = _nginx_locations(conf)
    for loc in ("= /api/chat/stream", "/api/chat/"):
        assert "zone=chat_ask" in locs[loc], loc
    for loc in ("= /api/documents/upload", "= /api/documents/upload/batch"):
        assert "zone=uploads" in locs[loc], loc


def test_stateful_stores_keep_data_on_named_volumes():
    """Recreating a container (image update, `up --build`) must not lose
    data. Redis is the exception on purpose: only an idempotency cache."""
    doc = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding='utf-8', errors='ignore'))
    expected = {
        "postgres": "/var/lib/postgresql/data",
        "minio": "/data",
        "redpanda": "/var/lib/redpanda/data",
    }
    for service, path in expected.items():
        mounts = [str(v) for v in doc["services"][service].get("volumes", [])]
        named = [m for m in mounts if m.endswith(":" + path) and not m.startswith((".", "/"))]
        assert named, f"{service} keeps {path} in the container layer"
        assert named[0].split(":")[0] in doc["volumes"], f"{service} volume not declared"


def test_nginx_unknown_api_path_is_json_404_not_the_spa():
    """An /api/ path no service owns must not fall through to `location /`
    (index.html with a 200, which made typo'd endpoints look like success)."""
    conf = (ROOT / "infra/nginx/nginx.conf").read_text(encoding='utf-8', errors='ignore')
    block = re.search(r"location /api/ \{(.*?)\}", conf, re.S)
    assert block, "no catch-all `location /api/` block"
    assert "default_type application/json" in block.group(1)
    assert re.search(r"return 404 '\{\"error\":\{\"code\":\"not_found\"", block.group(1))


def test_internal_routes_have_no_gateway_path():
    """/internal/ routes (service token, no user login) must stay off the
    gateway: nginx maps only /api/<prefix>/ to fixed service paths."""
    conf = (ROOT / "infra/nginx/nginx.conf").read_text(encoding='utf-8', errors='ignore')
    assert "/internal" not in conf


def test_every_service_checking_or_sending_the_internal_token_gets_it():
    # contract-risk-agent's clearance route (Oct 25) needs the same token
    # approval-inventory-agent sends, or every check is a 403 (fail closed).
    doc = yaml.safe_load((ROOT / "docker-compose.override.yml").read_text(encoding='utf-8', errors='ignore'))
    missing = []
    for svc, spec in doc["services"].items():
        image = (spec or {}).get("image", "")
        source = svc if (ROOT / "services" / svc).is_dir() else image.split("}-", 1)[-1]
        app = ROOT / "services" / source / "app"
        if app.is_dir() and any("INTERNAL_SERVICE_TOKEN" in f.read_text(encoding='utf-8', errors='ignore') for f in app.rglob("*.py")):
            if "INTERNAL_SERVICE_TOKEN" not in (spec.get("environment") or {}):
                missing.append(svc)
    assert missing == []
