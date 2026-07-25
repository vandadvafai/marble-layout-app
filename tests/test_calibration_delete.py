"""Delete rejected / missing-photo calibration records from the active
upload session.

Builds a synthetic upload session directly (no Excel / photo fixtures)
so the test runs in CI without the ``data/raw_test`` inputs the
end-to-end upload tests rely on.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from placement_engine.api.main import app
from placement_engine.calibration import (
    CalibrationRecord,
    CalibrationStatus,
    FACTORY_POLICY_VERSION,
    SourceType,
    count_by_status,
)
from placement_engine.calibration.storage import (
    new_project,
    save_records,
    save_standardized_inventory,
)

client = TestClient(app)


def _record(
    slab_id: str, status: CalibrationStatus,
    *, w: float = 1610, h: float = 2240,
    original: str | None = None, calibrated: str | None = None,
) -> CalibrationRecord:
    return CalibrationRecord(
        slab_id=slab_id,
        source_type=SourceType.RAW_PHOTO,
        excel_width_mm=w, excel_height_mm=h,
        usable_width_mm=w - 40, usable_height_mm=h - 40,
        calibration_status=status,
        factory_policy_version=FACTORY_POLICY_VERSION,
        original_image_path=original,
        calibrated_image_path=calibrated,
    )


@pytest.fixture()
def active_session(tmp_path, monkeypatch):
    """A synthetic active upload with one record per status."""
    monkeypatch.setenv("AVANDAD_DATA_DIR", str(tmp_path / "data"))
    import placement_engine.api.inventory_upload as iu
    from placement_engine.api.app_paths import ensure_dirs, resolve_app_paths

    iu.clear_active_upload()
    paths = resolve_app_paths()
    ensure_dirs(paths)
    project = new_project(paths.root / "projects")

    # Give the rejected slab real image files inside the project so the
    # delete has something to clean up.
    orig = project.original_images / "REJ.jpg"
    orig.write_bytes(b"\xff\xd8\xff\xd9")
    cal = project.calibrated_images / "REJ.jpg"
    cal.write_bytes(b"\xff\xd8\xff\xd9")

    records = [
        _record("APP", CalibrationStatus.APPROVED),
        _record("REV", CalibrationStatus.NEEDS_REVIEW),
        _record("MISS", CalibrationStatus.MISSING_PHOTO),
        _record("REJ", CalibrationStatus.REJECTED,
                original=str(orig), calibrated=str(cal)),
    ]
    save_records(project, records)
    save_standardized_inventory(
        project, records,
        source_meta={"excel_filename": "x.xlsx", "source_type": "step3_upload"},
    )
    session = iu.UploadSession(
        session_id=project.session_id, uploaded_at="now",
        excel_filename="x.xlsx", image_count=1, project_paths=project,
        clean_slabs_path=project.clean_slabs_file,
        summary=iu._summary_from_records(records),
        calibration_records=records,
    )
    iu._ACTIVE_UPLOAD = session
    yield session, project, orig, cal
    iu.clear_active_upload()


def test_delete_missing_photo_reduces_count(active_session):
    r = client.delete("/api/calibration/MISS")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["deleted"] is True
    assert body["slab_id"] == "MISS"
    assert body["counts"]["missing_photo"] == 0
    # MISS is gone from the returned records.
    assert all(rec["slab_id"] != "MISS" for rec in body["records"])


def test_delete_rejected_removes_record_and_image_files(active_session):
    _session, _project, orig, cal = active_session
    assert orig.exists() and cal.exists()
    r = client.delete("/api/calibration/REJ")
    assert r.status_code == 200, r.text
    assert r.json()["counts"]["rejected"] == 0
    # The image files inside the project were removed.
    assert not orig.exists()
    assert not cal.exists()


def test_delete_updates_persisted_files(active_session):
    _session, project, _orig, _cal = active_session
    client.delete("/api/calibration/MISS")
    # calibrations.json no longer lists the deleted slab.
    persisted = json.loads(project.calibrations_file.read_text())
    ids = {rec["slab_id"] for rec in persisted["records"]}
    assert "MISS" not in ids
    # clean_slabs.json is regenerated from the surviving approved rows.
    clean = json.loads(project.clean_slabs_file.read_text())
    clean_ids = {rec["slab_id"] for rec in clean["records"]}
    assert "MISS" not in clean_ids
    assert "APP" in clean_ids  # approved slab still standardized


def test_delete_approved_is_rejected_400(active_session):
    r = client.delete("/api/calibration/APP")
    assert r.status_code == 400
    # The record is untouched.
    session_counts = count_by_status(active_session[0].calibration_records)
    assert session_counts["approved"] == 1


def test_delete_needs_review_is_rejected_400(active_session):
    r = client.delete("/api/calibration/REV")
    assert r.status_code == 400


def test_delete_unknown_slab_is_404(active_session):
    r = client.delete("/api/calibration/NOPE")
    assert r.status_code == 404


def test_reject_stores_reason_and_clears_on_reapprove(active_session):
    r = client.post(
        "/api/calibration/REV/status",
        json={"status": "rejected", "reason": "Wrong slab in the photo"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["record"]["rejection_reason"] == "Wrong slab in the photo"
    # Re-approving clears the stored reason.
    r2 = client.post("/api/calibration/REV/status", json={"status": "approved"})
    assert r2.status_code == 200, r2.text
    assert r2.json()["record"]["rejection_reason"] is None


def test_reject_without_reason_is_allowed(active_session):
    r = client.post("/api/calibration/REV/status", json={"status": "rejected"})
    assert r.status_code == 200, r.text
    body = r.json()["record"]
    assert body["calibration_status"] == "rejected"
    # No reason supplied and none pre-existing → None (not an error).
    assert body["rejection_reason"] is None


def test_delete_without_active_session_is_404(tmp_path, monkeypatch):
    monkeypatch.setenv("AVANDAD_DATA_DIR", str(tmp_path / "empty"))
    import placement_engine.api.inventory_upload as iu
    iu.clear_active_upload()
    r = client.delete("/api/calibration/ANY")
    assert r.status_code == 404
    iu.clear_active_upload()
