"""Stabilization guards: a stale / zero-usable uploaded inventory must
never crash demo loading or resolve as a valid layout source.

Reproduces the reported bug: a project whose ``clean_slabs.json`` has 0
approved records (every row missing_photo / rejected) used to make the
Step-1 demo endpoints 500.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from placement_engine.api.main import app
from placement_engine.api.inventory_source import (
    clean_slabs_usable_count,
    resolve_inventory_source,
)
from placement_engine.calibration import (
    CalibrationRecord,
    CalibrationStatus,
    FACTORY_POLICY_VERSION,
    SourceType,
)
from placement_engine.calibration.storage import (
    new_project,
    save_records,
    save_standardized_inventory,
)

client = TestClient(app)


def _install_stale_upload(tmp_path, monkeypatch, statuses):
    monkeypatch.setenv("AVANDAD_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("AVANDAD_INVENTORY_PATH", raising=False)
    monkeypatch.delenv("STONELAYOUT_INVENTORY_PATH", raising=False)
    import placement_engine.api.inventory_upload as iu
    from placement_engine.api.app_paths import ensure_dirs, resolve_app_paths

    iu.clear_active_upload()
    paths = resolve_app_paths()
    ensure_dirs(paths)
    project = new_project(paths.root / "projects")
    records = [
        CalibrationRecord(
            slab_id=f"S{i}", source_type=SourceType.RAW_PHOTO,
            excel_width_mm=1600, excel_height_mm=2200,
            usable_width_mm=1560, usable_height_mm=2160,
            calibration_status=st,
            factory_policy_version=FACTORY_POLICY_VERSION,
        )
        for i, st in enumerate(statuses)
    ]
    save_records(project, records)
    save_standardized_inventory(
        project, records,
        source_meta={"excel_filename": "x.xlsx", "source_type": "step3_upload"},
    )
    session = iu.UploadSession(
        session_id=project.session_id, uploaded_at="now",
        excel_filename="x.xlsx", image_count=0, project_paths=project,
        clean_slabs_path=project.clean_slabs_file,
        summary=iu._summary_from_records(records),
        calibration_records=records,
    )
    iu._ACTIVE_UPLOAD = session
    return iu, project


@pytest.fixture()
def _cleanup():
    yield
    import placement_engine.api.inventory_upload as iu
    iu.clear_active_upload()


def test_clean_slabs_usable_count_reads_header(tmp_path):
    p = tmp_path / "clean_slabs.json"
    p.write_text('{"record_count": 3, "records": [1, 2, 3]}')
    assert clean_slabs_usable_count(p) == 3
    p.write_text('{"records": []}')
    assert clean_slabs_usable_count(p) == 0
    assert clean_slabs_usable_count(tmp_path / "missing.json") == 0


def test_zero_approved_upload_does_not_resolve_as_uploaded(
    tmp_path, monkeypatch, _cleanup,
):
    _install_stale_upload(
        tmp_path, monkeypatch,
        [CalibrationStatus.MISSING_PHOTO, CalibrationStatus.REJECTED],
    )
    src = resolve_inventory_source(tmp_path)
    # A 0-approved upload must fall through to "empty", not SOURCE_UPLOADED.
    assert src.source_label == "empty"
    assert src.is_empty


@pytest.mark.parametrize(
    "demo_id", ["l_shape", "apartment", "rectangle", "six_slab_grid"],
)
def test_demo_loads_despite_stale_empty_upload(
    tmp_path, monkeypatch, _cleanup, demo_id,
):
    _install_stale_upload(
        tmp_path, monkeypatch, [CalibrationStatus.MISSING_PHOTO],
    )
    r = client.get(f"/api/demo-layouts/{demo_id}")
    assert r.status_code == 200, r.text
    body = r.json()
    # Falls back to the deterministic sample plan; never 500.
    assert body["layout_source"] == "demo"
    assert body["layout"]["pieces"]


def test_nonempty_upload_still_drives_layout(tmp_path, monkeypatch, _cleanup):
    # A single approved slab is a usable inventory → resolver returns it.
    _install_stale_upload(
        tmp_path, monkeypatch,
        [CalibrationStatus.APPROVED, CalibrationStatus.MISSING_PHOTO],
    )
    src = resolve_inventory_source(tmp_path)
    assert src.source_label == "uploaded"
    assert not src.is_empty
    r = client.get("/api/demo-layouts/l_shape")
    assert r.status_code == 200, r.text
    assert r.json()["layout_source"] == "uploaded_inventory"
