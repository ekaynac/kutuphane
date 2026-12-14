"""#287: `compose.erasure.yaml` gives the publisher the installation signing key (read-only) and one writable folder for
the external erasure list, in both stacks; without the file the publisher is unchanged. `docker compose config`
level; skipped only without docker compose."""
import pytest

from test_compose_nomodels import _compose_available, _config

pytestmark = pytest.mark.skipif(not _compose_available(), reason="needs docker compose")
STACKS = ("compose.yaml", "deploy/compose.full.yaml")
KEY_TARGET, DIR_TARGET = "/run/kutuphane/signing-key.pem", "/var/lib/kutuphane/erasure"


def _publisher(stack: str, *extra: str, env: dict | None = None) -> dict:
    return _config(stack, *extra, env={"COMPOSE_PROFILES": "publisher", **(env or {})})["services"]["publisher"]


@pytest.fixture
def paths(tmp_path):
    key, folder = tmp_path / "installation-key.pem", tmp_path / "erasures"
    key.write_text("not read by config\n", encoding="utf-8")
    folder.mkdir()
    return {"KUTUPHANE_SIGNING_KEY_FILE": str(key), "KUTUPHANE_ERASURE_DIR": str(folder)}


@pytest.mark.parametrize("stack", STACKS)
def test_without_the_file_the_publisher_has_no_key_and_no_writable_path(stack, paths):
    pub = _publisher(stack, env=paths)  # the settings alone change nothing
    assert "KUTUPHANE_SIGNING_KEY" not in pub.get("environment", {})
    assert not pub.get("volumes")
    assert pub["read_only"] is True


@pytest.mark.parametrize("stack", STACKS)
def test_the_file_mounts_the_key_read_only_and_one_writable_folder(stack, paths):
    pub = _publisher(stack, "compose.erasure.yaml", env=paths)
    assert pub["environment"]["KUTUPHANE_SIGNING_KEY"] == KEY_TARGET
    mounts = {v["target"]: v for v in pub["volumes"]}
    assert set(mounts) == {KEY_TARGET, DIR_TARGET}
    key, folder = mounts[KEY_TARGET], mounts[DIR_TARGET]
    assert key["type"] == folder["type"] == "bind"
    assert key["source"] == paths["KUTUPHANE_SIGNING_KEY_FILE"] and key["read_only"] is True
    assert folder["source"] == paths["KUTUPHANE_ERASURE_DIR"] and not folder.get("read_only")
    # no host path is created (some compose versions leave the false value out of the rendered config)
    assert not key.get("bind", {}).get("create_host_path") and not folder.get("bind", {}).get("create_host_path")
    assert pub["read_only"] is True  # the root filesystem stays read-only


@pytest.mark.parametrize("missing", ["KUTUPHANE_SIGNING_KEY_FILE", "KUTUPHANE_ERASURE_DIR"])
def test_a_missing_path_stops_config_and_names_the_setting(missing, paths):
    env = {k: v for k, v in paths.items() if k != missing}
    with pytest.raises(AssertionError, match=missing):
        _config("compose.yaml", "compose.erasure.yaml", env=env)
