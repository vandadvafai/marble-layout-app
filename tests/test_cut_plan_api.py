"""POST /api/v1/cut-plans, /check and /dxf — the stateless OS surface."""
from __future__ import annotations

import copy
import io
import threading
import zipfile

import ezdxf
import pytest
from fastapi.testclient import TestClient

from placement_engine.api.main import app

client = TestClient(app)
URL = "/api/v1/cut-plans"


HARD_RUN_OUT = {"run_out_mm": {"value": 100, "kind": "never_break"}}
SOFT_RUN_OUT = {"run_out_mm": {"value": 100, "kind": "prefer"}}


def _request(**extra) -> dict:
    body = {
        "slabs": [{
            "slab_id": "os-slab-001", "serial": "MADE-UP-0001",
            "length_cm": 300, "width_cm": 200, "thickness_cm": 2,
            "ownership": "company", "material": "granite", "finish": "polished",
            "status": "ok_to_cut",
            "defects": [
                {"id": "d-1", "type": "crack", "action": "avoid",
                 "x": 0.8, "y": 0.1, "length_cm": 20, "width_cm": 15},
                {"id": "d-2", "type": "stain", "action": "show"},
            ],
        }],
        "pieces": [
            {"code": "ST-01", "quantity": 3, "length_cm": 100, "width_cm": 50},
            {"code": " ST 02 ", "quantity": 1, "length_cm": 60, "width_cm": 60,
             "slab_id": "os-slab-001", "can_rotate": False},
        ],
    }
    body.update(extra)
    return body


def test_plan_returns_checked_options_in_mm():
    r = client.post(URL, json=_request())
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["contract_version"] == "3"
    assert 1 <= len(data["options"]) <= 3
    for option in data["options"]:
        assert option["check"]["passed"] is True
        assert option["figures"]["pieces_placed"] == 4
        slab = option["slabs"][0]
        assert (slab["slab_id"], slab["length_mm"], slab["width_mm"]) == ("os-slab-001", 3000, 2000)
        assert {"shared_cuts", "cuts_stopping_inside"} <= set(option["figures"])
        keys = sorted((p["code"], p["instance"]) for p in slab["pieces"])
        assert keys == [(" ST 02 ", 1), ("ST-01", 1), ("ST-01", 2), ("ST-01", 3)]
        for cut in slab["cuts"]:
            assert len(cut["start_mm"]) == 2 and len(cut["end_mm"]) == 2
        # The 'avoid' defect: its CENTRE is 2400 mm from the left and
        # 200 mm below the top, so it spans x 2300-2500, y 1725-1875.
        defect = next(d for d in slab["defects"] if d["id"] == "d-1")
        assert (defect["x_mm"], defect["y_mm"], defect["length_mm"], defect["width_mm"]) == (
            2300, 1725, 200, 150)


def test_plan_reports_rules_used_unconfirmed_and_not_checked():
    data = client.post(URL, json=_request(rules={"run_out_mm": 80})).json()
    assert data["rules_used"]["run_out_mm"]["value"] == 80
    assert data["rules_used"]["blade_width_mm"] == {
        "value": 3.5, "unit": "mm", "kind": "never_break", "status": "confirmed",
        "note": data["rules_used"]["blade_width_mm"]["note"]}
    assert "run_out_mm" in data["unconfirmed_rules"]
    assert "blade_width_mm" not in data["unconfirmed_rules"]
    assert "min_piece_side_mm" in data["rules_not_checked"]


def test_defect_without_position_is_a_warning():
    data = client.post(URL, json=_request()).json()
    assert any("d-2" in w and "not guessed" in w for w in data["warnings"])


@pytest.mark.parametrize("mutate", [
    lambda b: b["rules"].update({"piece_gap_mm": 5}),
    lambda b: b["slabs"].append(copy.deepcopy(b["slabs"][0])),
    lambda b: b["slabs"][0].update({"length_cm": 0}),
    lambda b: b["slabs"][0].update({"ownership": "bank"}),
    lambda b: b["pieces"][0].update({"quantity": 0}),
    lambda b: b.update({"surprise": 1}),
])
def test_bad_requests_are_rejected(mutate):
    body = _request(rules={})
    mutate(body)
    assert client.post(URL, json=body).status_code == 422


def test_check_accepts_a_returned_plan_and_rejects_a_broken_edit():
    body = _request()
    option = client.post(URL, json=body).json()["options"][0]

    ok = client.post(f"{URL}/check", json={**body, "plan": option})
    assert ok.status_code == 200, ok.text
    assert ok.json()["check"]["passed"] is True

    edited = copy.deepcopy(option)
    a, b = edited["slabs"][0]["pieces"][:2]
    b["x_mm"], b["y_mm"] = a["x_mm"] + 10, a["y_mm"] + 10   # dragged onto a neighbour
    bad = client.post(f"{URL}/check", json={**body, "plan": edited}).json()
    assert bad["check"]["passed"] is False
    assert "no_overlap" in {e["rule"] for e in bad["check"]["errors"]}


def test_check_works_out_cuts_for_a_hand_made_layout():
    body = _request()
    body["slabs"][0]["defects"] = []
    plan = {"slabs": [{
        "slab_id": "os-slab-001", "length_mm": 3000, "width_mm": 2000,
        "pieces": [
            {"code": "ST-01", "instance": 1, "x_mm": 0, "y_mm": 0, "length_mm": 1000, "width_mm": 500},
            {"code": "ST-01", "instance": 2, "x_mm": 1003.5, "y_mm": 0, "length_mm": 1000, "width_mm": 500},
            {"code": "ST-01", "instance": 3, "x_mm": 0, "y_mm": 503.5, "length_mm": 1000, "width_mm": 500},
            {"code": " ST 02 ", "instance": 1, "x_mm": 1003.5, "y_mm": 603.5, "length_mm": 600, "width_mm": 600},
        ],
    }]}
    # " ST 02 " is not lined up with its neighbours and sits closer than the
    # run-out. As "prefer" that is a warning, counted on the slab ...
    data = client.post(f"{URL}/check", json={**body, "plan": plan, "rules": SOFT_RUN_OUT}).json()
    assert data["cuts_were_derived"] is True
    assert data["check"]["passed"] is True, data["check"]["errors"]
    assert "run_out_clear" in {w["rule"] for w in data["check"]["warnings"]}
    assert data["plan"]["slabs"][0]["run_out_clashes"] >= 1
    assert data["plan"]["figures"]["run_out_clashes"] >= 1
    # ... and as a hard rule, the default, it cannot be cut as laid out.
    for rules in (HARD_RUN_OUT, {}):
        data = client.post(f"{URL}/check", json={**body, "plan": plan, "rules": rules}).json()
        assert data["check"]["passed"] is False
        assert "run_out_clear" in {e["rule"] for e in data["check"]["errors"]}

    plan["slabs"][0]["pieces"][3]["y_mm"] = 700   # 100 mm clear of the pieces below
    plan["slabs"][0]["pieces"][3]["x_mm"] = 1100
    data = client.post(f"{URL}/check", json={**body, "plan": plan}).json()
    assert data["check"]["passed"] is True, data["check"]["errors"]
    assert data["plan"]["slabs"][0]["cuts"], "cuts are returned"
    assert data["plan"]["figures"]["shared_cuts"] >= 1


def test_check_collision_rule_through_the_api():
    """Aligned pair passes; ends 20 mm apart with no run-out space fails;
    the same pair 100 mm apart passes."""
    slabs = [{"slab_id": "os-slab-002", "length_cm": 300, "width_cm": 200, "status": "ok_to_cut"}]
    pieces = [{"code": "A", "length_cm": 100, "width_cm": 50},
              {"code": "B", "length_cm": 100, "width_cm": 52}]

    def run(b_x, b_width_cm=52):
        pcs = [pieces[0], {**pieces[1], "width_cm": b_width_cm}]
        plan = {"slabs": [{"slab_id": "os-slab-002", "length_mm": 3000, "width_mm": 2000, "pieces": [
            {"code": "A", "instance": 1, "x_mm": 0, "y_mm": 0, "length_mm": 1000, "width_mm": 500},
            {"code": "B", "instance": 1, "x_mm": b_x, "y_mm": 0, "length_mm": 1000,
             "width_mm": b_width_cm * 10},
        ]}]}
        return client.post(f"{URL}/check", json={
            "slabs": slabs, "pieces": pcs, "plan": plan, "recompute_cuts": True,
            "rules": rules or {}}).json()

    rules = HARD_RUN_OUT
    assert run(1003.5, b_width_cm=50)["check"]["passed"] is True
    assert run(1003.5)["check"]["passed"] is False
    assert run(1100)["check"]["passed"] is True

    rules = None                     # the default is the hard rule
    assert run(1003.5)["check"]["passed"] is False

    # As "prefer" the same clash is a warning with a count, not an error.
    rules = SOFT_RUN_OUT
    soft = run(1003.5)
    assert soft["check"]["passed"] is True
    assert soft["plan"]["figures"]["run_out_clashes"] == 1
    (warning,) = [w for w in soft["check"]["warnings"] if w["rule"] == "run_out_clear"]
    assert warning["slab_id"] == "os-slab-002" and warning["pieces"] == ["B#1"]
    assert run(1100)["plan"]["figures"]["run_out_clashes"] == 0


def test_dxf_export_is_a_zip_with_one_drawing_per_slab_and_a_table():
    body = _request()
    body["slabs"].append({"slab_id": "os-slab-009", "serial": "MADE-UP-0001",
                          "length_cm": 120, "width_cm": 70, "ownership": "customer",
                          "status": "checked_ok"})
    body["pieces"].append({"code": "CU-1", "length_cm": 100, "width_cm": 50, "slab_id": "os-slab-009"})
    option = client.post(URL, json=body).json()["options"][0]
    r = client.post(f"{URL}/dxf", json={**body, "plan": option, "project_name": "Made Up Villa"})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "application/zip"
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    names = zf.namelist()
    dxfs = sorted(n for n in names if n.endswith(".dxf"))
    assert len(dxfs) == 2 and "cut_table.csv" in names
    assert len([n for n in names if n.endswith(".png")]) == 2
    assert zf.read([n for n in names if n.endswith(".png")][0])[:8] == b"\x89PNG\r\n\x1a\n"

    doc = ezdxf.read(io.StringIO(zf.read(dxfs[0]).decode("utf-8")))
    msp = doc.modelspace()
    layers = {e.dxf.layer for e in msp}
    assert {"SLAB_BOUNDARY", "SLAB_USABLE_AREA", "CUT_PIECES", "DIMENSIONS", "LABELS"} <= layers
    assert len([e for e in msp.query("LWPOLYLINE") if e.dxf.layer == "SLAB_BOUNDARY"]) == 1
    assert len([e for e in msp.query("LWPOLYLINE") if e.dxf.layer == "CUT_PIECES"]) == 4

    table = zf.read("cut_table.csv").decode("utf-8-sig").splitlines()
    assert table[0] == (
        "slab_id,serial,code,instance,length_mm,width_mm,x_mm,y_mm,rotation_deg,shape,flags,"
        "outside_usable_mm,needs_approval,vein_locked")
    assert len(table) == 1 + 5
    assert any(row.startswith("os-slab-009,MADE-UP-0001,CU-1,1,1000.0,500.0,") for row in table)


def test_dxf_export_can_plan_by_objective_and_skip_pngs():
    r = client.post(f"{URL}/dxf", json={**_request(), "objective": "fewest_cuts", "include_png": False})
    assert r.status_code == 200
    names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    assert not any(n.endswith(".png") for n in names)


def test_dxf_export_refuses_a_plan_that_fails_the_check_and_names_slab_and_pieces():
    body = _request()
    option = client.post(URL, json=body).json()["options"][0]
    a, b = option["slabs"][0]["pieces"][:2]
    b["x_mm"], b["y_mm"] = a["x_mm"] + 10, a["y_mm"] + 10
    r = client.post(f"{URL}/dxf", json={**body, "plan": option})
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert detail["error"] == "cut_plan_check_failed"
    assert "os-slab-001" in detail["message"]
    assert f"{a['code']}#{a['instance']}" in detail["message"]
    assert detail["check"]["passed"] is False


def test_endpoints_are_stateless_and_keep_no_files(tmp_path, monkeypatch):
    monkeypatch.setenv("AVANDAD_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.chdir(tmp_path)
    body = _request()
    first = client.post(URL, json=body).json()
    client.post(URL, json={**body, "pieces": [{"code": "OTHER", "length_cm": 250, "width_cm": 150}]})
    client.post(f"{URL}/dxf", json=body)
    again = client.post(URL, json=body).json()
    assert first == again, "an earlier request changed a later answer"
    assert list(tmp_path.rglob("*")) == [], "the engine wrote files"


def test_two_requests_at_once_do_not_affect_each_other():
    body_a = _request()
    body_b = {
        "slabs": [{"slab_id": "os-b-1", "length_cm": 280, "width_cm": 160, "ownership": "customer",
                   "status": "ok_to_cut"},
                  {"slab_id": "os-b-2", "length_cm": 320, "width_cm": 180, "status": "ok_to_cut"}],
        "pieces": [{"code": "B-1", "quantity": 6, "length_cm": 90, "width_cm": 40},
                   {"code": "B-2", "quantity": 2, "length_cm": 150, "width_cm": 70}],
        "rules": {"blade_width_mm": 3.25, "edge_trim_mm": 10},
    }
    expected = {"a": client.post(URL, json=body_a).json(), "b": client.post(URL, json=body_b).json()}
    assert expected["a"] != expected["b"]
    wrong: list[str] = []

    def hammer(name, body):
        local = TestClient(app)
        for _ in range(15):
            if local.post(URL, json=body).json() != expected[name]:
                wrong.append(name)

    threads = [threading.Thread(target=hammer, args=(n, b))
               for n, b in (("a", body_a), ("b", body_b), ("a", body_a), ("b", body_b))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not wrong
