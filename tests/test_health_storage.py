from backend.services.health import storage_check
from common.config import Settings


def test_storage_fails_without_marker(tmp_path):
    st = Settings(data_root=tmp_path, require_storage_marker=True)
    r = storage_check(st)
    assert r["status"] == "FAIL" and "not mounted" in r["detail"]


def test_storage_fails_when_root_missing(tmp_path):
    assert storage_check(Settings(data_root=tmp_path / "nope"))["status"] == "FAIL"


def test_storage_ok_with_marker_and_low_space_warns(tmp_path):
    (tmp_path / ".stockdata_marker").write_text("x")
    assert storage_check(Settings(data_root=tmp_path, min_free_gb=0.0001))["status"] == "OK"
    assert storage_check(Settings(data_root=tmp_path, min_free_gb=10**9))["status"] == "WARN"


def test_marker_check_can_be_disabled_for_dev(tmp_path):
    assert storage_check(Settings(data_root=tmp_path, require_storage_marker=False, min_free_gb=0.0001))["status"] == "OK"
