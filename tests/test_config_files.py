import yaml

from common.config import AppConfig, load_app_config
from tests.conftest import ROOT


def test_default_yaml_matches_model_defaults():
    assert load_app_config(ROOT / "config").model_dump() == AppConfig().model_dump()


def test_compose_files_parse_and_postgres_not_published():
    pi = yaml.safe_load((ROOT / "docker-compose.pi.yml").read_text())
    assert "ports" not in pi["services"]["postgres"], "PostgreSQL must never be published"
    for svc in ("backend", "dashboard"):
        assert all(p.startswith("${SIP_BIND_ADDR") for p in pi["services"][svc]["ports"])
    # data dirs come from the HDD bind mount and must not auto-create host paths on the SD card
    vols = pi["services"]["postgres"]["volumes"][0]
    assert vols["bind"]["create_host_path"] is False
    assert {"postgres", "migrate", "backend", "dashboard", "pi-worker"} <= set(pi["services"])
    yaml.safe_load((ROOT / "docker-compose.tower.yml").read_text())


def test_env_example_has_no_real_secrets_and_all_names_used():
    text = (ROOT / ".env.example").read_text()
    assert "CHANGE_ME" in text
    for line in text.splitlines():
        if line.startswith(("SIP_TELEGRAM_BOT_TOKEN=", "SIP_KITE_API_KEY=", "SIP_KITE_ACCESS_TOKEN=")):
            assert line.split("=", 1)[1].strip() == ""
    from common.config import Settings
    names = {k.split("=")[0] for k in text.splitlines() if k.startswith("SIP_")}
    fields = {"SIP_" + f.upper() for f in Settings.model_fields}
    compose_only = {"SIP_HOST_DATA_ROOT", "SIP_BIND_ADDR", "SIP_API_PORT", "SIP_DASHBOARD_PORT", "SIP_PI_RAM_PROFILE", "SIP_OWNER_PASSWORD",
                    "SIP_APP_PASSWORD", "SIP_BACKUP_KEEP_DAILY", "SIP_BACKUP_KEEP_WEEKLY", "SIP_BACKUP_TOWER_TARGET", "SIP_BACKUP_SECONDARY_DIR"}
    assert names - fields - compose_only == set(), "env vars in .env.example unknown to Settings"


def test_gitignore_blocks_env():
    gi = (ROOT / ".gitignore").read_text().splitlines()
    assert ".env" in gi and "!.env.example" in gi


def test_shell_scripts_are_syntactically_valid():
    import subprocess
    for sh in sorted((ROOT / "scripts").rglob("*.sh")) + [ROOT / "docker/postgres/init/01-roles.sh"]:
        r = subprocess.run(["bash", "-n", str(sh)], capture_output=True, text=True)
        assert r.returncode == 0, f"{sh}: {r.stderr}"
