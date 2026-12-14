"""#287: `compose.erasure.yaml` gives the publisher the installation signing key (read-only) and one writable folder for
the external erasure list, in both stacks; without the file the publisher is unchanged. `docker compose config`
level; skipped only without docker compose."""
import pytest
import yaml

from test_compose_nomodels import ROOT, _compose_available, _config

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
    for mount in (key, folder):  # a rendered value, where this compose version prints one, is false
        assert (mount.get("bind") or {}).get("create_host_path", False) is False
    assert pub["read_only"] is True  # the root filesystem stays read-only


def test_no_bind_source_is_ever_created():
    """Without `create_host_path: false` Compose v5 creates a missing source folder (checked by hand on v5.2.0: the
    mutant made the folder; the shipped file gets `bind source path does not exist`). Some Compose versions leave a
    false value out of `config`, so the rendered config cannot show a removed line: the file must declare it."""
    mounts = yaml.safe_load((ROOT / "compose.erasure.yaml").read_text(encoding="utf-8"))["services"]["publisher"]["volumes"]
    assert len(mounts) == 2
    assert all(m["type"] == "bind" and m["bind"]["create_host_path"] is False for m in mounts)


@pytest.mark.parametrize("missing", ["KUTUPHANE_SIGNING_KEY_FILE", "KUTUPHANE_ERASURE_DIR"])
def test_a_missing_path_stops_config_and_names_the_setting(missing, paths):
    env = {k: v for k, v in paths.items() if k != missing}
    with pytest.raises(AssertionError, match=missing):
        _config("compose.yaml", "compose.erasure.yaml", env=env)
