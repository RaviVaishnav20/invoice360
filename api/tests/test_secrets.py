"""Each service gets only its own secrets (S-36.8, review M11).

The `cli` test container mounts the files these check at /repo: the list of secret names that
infra/settings-env.sh takes out of .env, .env.example and the two Compose files.
"""

import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import SecretStr

from app.config import ROLE_SECRETS, SECRET_NAMES, Settings

REPO = Path("/repo")
if not (REPO / "docker-compose.yml").exists():
    pytest.skip(
        "runs in the cli container, which mounts the Compose files", allow_module_level=True
    )

SERVING = {n.upper() for n in ROLE_SECRETS["api"]} | {
    "FOUNDRY_CLAUDE_API_KEY",
    "FOUNDRY_GPT_API_KEY",
    "GOOGLE_CLIENT_SECRET",
}
MAINTENANCE = SERVING | {n.upper() for n in ROLE_SECRETS["maintenance"]} | {"BACKUP_KEY"}
# The secrets each service may get. A service missing here gets none.
ALLOWED: dict[str, set[str]] = {
    "db": {"POSTGRES_PASSWORD"},
    "migrate": {n.upper() for n in ROLE_SECRETS["migrate"]},
    "api": SERVING,
    "worker": SERVING,
    "worker-llm": SERVING,
    "worker-maintenance": MAINTENANCE,
    "beat": {"REDIS_URL"},
    "cli": MAINTENANCE,
    "caddy": {"CLOUDFLARE_API_TOKEN"},
    "cloudflared": {"CLOUDFLARE_TUNNEL_TOKEN"},
}
_SECRET_LIKE = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD)$|^(DATABASE|DATABASE_OWNER|REDIS)_URL$")


class _Loader(yaml.SafeLoader):
    """Reads Compose's `!reset` and `!override` tags as the plain value they carry."""


def _tagged(loader: yaml.SafeLoader, node: yaml.Node) -> Any:
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node, deep=True)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node, deep=True)
    assert isinstance(node, yaml.ScalarNode)
    return loader.construct_scalar(node)


_Loader.add_constructor("!reset", _tagged)
_Loader.add_constructor("!override", _tagged)


def _compose(name: str) -> dict[str, Any]:
    data: dict[str, Any] = yaml.load((REPO / name).read_text(), Loader=_Loader)  # noqa: S506
    return data


def _secret_names() -> set[str]:
    lines = (REPO / "infra/secret-names.txt").read_text().splitlines()
    return {line.strip() for line in lines if line.strip() and not line.startswith("#")}


def _env_names(service: dict[str, Any]) -> set[str]:
    env = service.get("environment") or {}
    if isinstance(env, list):
        return {item.split("=", 1)[0] for item in env}
    return set(env)


def test_every_secret_setting_is_on_the_list() -> None:
    listed = _secret_names()
    fields = {
        name.upper()
        for name, field in Settings.model_fields.items()
        if field.annotation is SecretStr or SecretStr in getattr(field.annotation, "__args__", ())
    }
    assert fields == {n.upper() for n in SECRET_NAMES}
    assert fields <= listed


def test_every_secret_in_the_env_example_is_on_the_list() -> None:
    names = {
        m.group(1)
        for m in re.finditer(r"^#?\s*([A-Z][A-Z0-9_]*)=", (REPO / ".env.example").read_text(), re.M)
    }
    secret_like = {n for n in names if _SECRET_LIKE.search(n)}
    # Names of settings that look secret but only count or point at things.
    secret_like -= {"RATE_LIMIT_TOKENS_PER_MINUTE", "RATE_LIMIT_TOKEN_UPLOAD_PER_MINUTE"}
    assert secret_like <= _secret_names()


@pytest.mark.parametrize("file", ["docker-compose.yml", "docker-compose.prod.yml"])
def test_each_service_gets_only_its_own_secrets(file: str) -> None:
    secrets = _secret_names()
    for name, service in _compose(file)["services"].items():
        given = _env_names(service) & secrets
        assert given <= ALLOWED.get(name, set()), f"{name} gets {sorted(given)}"
        env_files = service.get("env_file") or []
        env_files = [env_files] if isinstance(env_files, str) else env_files
        assert ".env" not in env_files, f"{name} reads the whole .env"


def test_the_renderer_has_no_secrets_volumes_or_internet() -> None:
    dev = _compose("docker-compose.yml")
    renderer = dev["services"]["renderer"]
    assert "env_file" not in renderer
    assert _env_names(renderer) == {"HOME"}
    assert renderer["networks"] == ["render"]
    assert dev["networks"]["render"]["internal"] is True
    assert "seccomp=./infra/chromium-seccomp.json" in renderer["security_opt"]
    assert all(v.endswith(":ro") for v in renderer.get("volumes", []))
    assert _compose("docker-compose.prod.yml")["services"]["renderer"]["volumes"] == []


def test_production_mounts_no_source() -> None:
    for name, service in _compose("docker-compose.prod.yml")["services"].items():
        for volume in service.get("volumes") or []:
            assert not volume.startswith(("./api", "./web", "./schemas")), f"{name}: {volume}"


def test_only_the_volume_fixer_and_the_cli_run_as_root() -> None:
    services = _compose("docker-compose.yml")["services"]
    root = {name for name, s in services.items() if str(s.get("user")) in ("root", "0")}
    assert root == {"volume-init", "cli"}
    assert _env_names(services["volume-init"]) == set()
