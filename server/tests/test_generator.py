"""Drawing-to-program: deterministic generator, proven-program data, drawings, API flow."""

import ast
import re
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.db.models import AuditLog, FeatureTable, Machine, Program, Role, Tool
from app.gcode.backplot import backplot
from app.gcode.generator import ToolInfo, fmt, generate, read_geometry
from app.gcode.proven_data import clearance, extract, proven_data, spindle_direction
from app.gcode.validator import MachineContext, validate
from app.seed import seed_demo_lmw
from app.services.feature_tables import data_hash
from tests.conftest import UserFactory, headers_for


def nof(text: str) -> list[str]:
    """Program lines without a trailing feed word: for checking the geometry of a contour whose
    corner blocks carry their own (slower) finishing feed."""
    return [re.sub(r"F[\d.]+$", "", ln) for ln in text.splitlines()]


REPO = Path(__file__).resolve().parents[2]


def cell(v: Any) -> dict[str, Any]:
    return {"ai": None, "value": v, "confirmed": True}


def feat(t: str, **kw: Any) -> dict[str, Any]:
    return {"type": t, "fields": {k: cell(v) for k, v in kw.items()}}


def sleeve() -> dict[str, Any]:
    return {
        "header": {
            "material_grade": cell("EN8"),
            "bar_diameter": cell(50.0),
            "overall_length": cell(40.0),
        },
        "features": [
            feat("face", position=0.0, tol_plus=0.0, tol_minus=-0.1),
            feat("drill", diameter=20.0, depth=45.0, tol_plus=0.1, tol_minus=0.0),
            feat("chamfer", size=1.0, angle=45.0, tol_plus=0.0, tol_minus=0.0),
            feat("od", diameter=30.0, length=15.0, tol_plus=0.0, tol_minus=-0.05),
            feat("radius", radius=0.5, tol_plus=0.0, tol_minus=0.0),
            feat("od", diameter=45.0, length=25.0, tol_plus=0.0, tol_minus=-0.05),
            feat("chamfer", size=0.5, angle=45.0, tol_plus=0.0, tol_minus=0.0),
            feat("bore", diameter=26.0, depth=10.0, tol_plus=0.05, tol_minus=0.0),
            feat("bore", diameter=22.0, depth=30.0, tol_plus=0.05, tol_minus=0.0),
            feat("groove", diameter=27.0, width=4.0, position=11.0, tol_plus=0.0, tol_minus=-0.1),
            feat("thread", size="M30", pitch=1.5, length=10.0, tol_class="6g"),
        ],
    }


TOOLS = [
    ToolInfo("T0101", "drill", "20 U DRILL", None),
    ToolInfo("T0202", "od_rough", "WNMG 0.8 RG", 0.8),
    ToolInfo("T0303", "od_finish", "TNMG 0.4 FIN", 0.4),
    ToolInfo("T0404", "parting", "3MM PARTING", None),
    ToolInfo("T0505", "bore", "BORE FIN", 0.4),
    ToolInfo("T0606", "groove", "3MM GROOVING", None),
    ToolInfo("T0707", "thread", "THREAD", None),
]


def setup() -> dict[str, dict[str, Any]]:
    return {
        "general": {"clearance": 2.0, "spindle_direction": "M4", "part_off": "yes", "grip": 10.0},
        "drill": {"tool_code": "T0101", "rpm": 800, "feed": 0.05, "peck": 5.0, "retract": 1.0},
        "rough": {
            "tool_code": "T0202",
            "rpm": 1800,
            "feed": 0.2,
            "depth_of_cut": 1.0,
            "retract": 0.5,
            "finish_allow_x": 0.4,
            "finish_allow_z": 0.0,
            "face_stock": 1.0,
        },
        "finish": {"tool_code": "T0303", "rpm": 2500, "feed": 0.15},
        "bore": {
            "tool_code": "T0505",
            "rpm": 2000,
            "feed": 0.15,
            "finish_feed": 0.12,
            "depth_of_cut": 0.8,
            "retract": 0.5,
            "finish_allow_x": 0.3,
            "finish_allow_z": 0.0,
        },
        "groove": {
            "tool_code": "T0606",
            "rpm": 1200,
            "feed": 0.05,
            "width": 3.0,
            "ref_edge": "left",
        },
        "thread": {
            "tool_code": "T0707",
            "rpm": 800,
            "first_depth": 0.3,
            "min_depth": 0.05,
            "finish_allowance": 0.05,
            "finish_passes": 1,
        },
        "part": {"tool_code": "T0404", "rpm": 1000, "feed": 0.05, "width": 3.0, "ref_edge": "left"},
    }


def gen(data: dict[str, Any] | None = None, s: dict[str, Any] | None = None, **kw: Any) -> Any:
    return generate(
        data or sleeve(),
        program_number=kw.get("program_number", 1001),
        part_number="TEST-1",
        title="SLEEVE",
        setup=s if s is not None else setup(),
        tools=kw.get("tools", TOOLS),
        rpm_max=kw.get("rpm_max", 3000),
    )


# ------------------------------------------------------------------ generator


def test_full_sleeve_program_is_valid_and_plots() -> None:
    r = gen()
    assert r.problems == [] and r.text
    lines = r.text.splitlines()
    assert lines[0] == "%" and lines[1] == "O1001(TEST-1 SLEEVE)" and lines[-1] == "%"
    v = validate(r.text, MachineContext({t.tool_code for t in TOOLS}, None, 3000))
    assert v.errors == [] and v.warnings == []
    plot = backplot(r.text).to_dict(stock=None)
    assert plot["warnings"] == []
    assert plot["bounds"]["z_min"] == -45.0  # drill depth
    assert [op["key"] for op in r.operations] == [
        "drill",
        "rough",
        "finish",
        "bore",
        "groove",
        "thread",
        "part",
    ]


def test_geometry_values_are_exact() -> None:
    text = gen().text
    # diameters are cut at the middle of their tolerance, as the proven programs do:
    # OD 30 (0/-0.05) -> 29.975, OD 45 (0/-0.05) -> 44.975, bore 26 (+0.05/0) -> 26.025.
    # chamfer 1x45 on OD30, radius 0.5 on OD45, entry chamfer 0.5x45 on bore 26
    for line in (
        "N100G0X27.975",
        "G1X29.975Z-1.0",
        "G3X44.975Z-15.5R0.5",
        "N300G0X27.025",
        "G1X26.025Z-0.5",
    ):
        assert line in nof(text)
    # M30x1.5-6g: ISO depth 0.61343*1.5 = 0.920 (basic minor 28.16), cut deeper by es 0.0315
    # + Td2/2 0.0748 so the pitch diameter lands mid 6g (28.920, band 28.845-28.994)
    assert "G76X28.054Z-10.0P920Q300F1.5" in text
    # groove Ø27 (26.95 mid tol) 4 wide at 11, 3 mm insert set on its left edge: roughed
    # leaving 0.1 on each wall and the bottom, then one finishing pass: in 0.1 to the back wall
    # (Z-15 = the Ø45 shoulder), down it, dwell 1.5 turns, along the bottom to the front wall
    # (blade Z-14..-11), dwell, up the wall to 0.5 a side over the Ø29.975 OD
    groove = text.split("T0606\n")[1].split("G28U0W0")[0]
    assert "G0Z-14.1\nG0X30.975\nG1X27.15F0.05\nG0X30.975\nG0Z-14.9\nG1X27.15F0.05" in groove
    assert (
        "G0Z-14.9\nG1X27.15F0.05\nG0X30.975\nG1Z-15.0F0.05\nX26.95\nG4X0.075\n"
        "G1Z-14.0\nG4X0.075\nG1X30.975\nG0X54.0" in groove
    )
    # part off a 40 long part with a 3 mm blade set on its left edge
    assert "G0Z-43.0" in text
    # facing past the drilled hole by the nose radius
    assert "G1X18.4F0.2" in text


def test_same_inputs_same_program() -> None:
    assert gen().text == gen().text


def test_generator_has_no_ai_and_no_randomness() -> None:
    path = REPO / "server" / "app" / "gcode" / "generator.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imported = {
        (n.module or "") if isinstance(n, ast.ImportFrom) else a.name
        for n in ast.walk(tree)
        if isinstance(n, ast.Import | ast.ImportFrom)
        for a in (n.names if isinstance(n, ast.Import) else [n])  # type: ignore[attr-defined]
    }
    assert not any(m.startswith(("app.ai", "random", "time", "datetime")) for m in imported)


def test_every_missing_setup_value_is_reported_never_guessed() -> None:
    s = setup()
    del s["rough"]["face_stock"]
    s["finish"]["rpm"] = ""
    del s["general"]["part_off"]
    r = gen(s=s)
    assert r.text is None
    assert "Face and rough turn (G71): Stock on the front face not entered." in r.problems
    assert "Finish turn (G70): Spindle speed (G97) not entered." in r.problems
    assert any("Part off" in p for p in r.problems)


def test_missing_table_value_is_reported() -> None:
    data = sleeve()
    data["header"]["bar_diameter"] = cell(None)
    r = gen(data)
    assert r.text is None and "Bar diameter: not entered." in r.problems


def test_tool_must_be_on_the_machine_and_the_right_type() -> None:
    s = setup()
    s["finish"]["tool_code"] = "T0909"
    s["drill"]["tool_code"] = "T0202"
    r = gen(s=s)
    assert any("T0909 is not in this machine's tool list" in p for p in r.problems)
    assert any("T0202 is a 'od_rough' tool" in p for p in r.problems)


def test_rpm_above_machine_maximum_is_refused() -> None:
    r = gen(rpm_max=2000)
    assert any("2500 rpm is above the machine maximum" in p for p in r.problems)


def test_od_must_grow_towards_the_chuck() -> None:
    data = sleeve()
    data["features"][5]["fields"]["diameter"] = cell(28.0)
    _, problems = read_geometry(data)
    assert any("not bigger than the step before" in p for p in problems)


def test_groove_insert_wider_than_groove_is_refused() -> None:
    s = setup()
    s["groove"]["width"] = 5.0
    assert any("wider than the" in p for p in gen(s=s).problems)


def test_simple_shaft_without_bore_or_part_off() -> None:
    data = {
        "header": {
            "material_grade": cell("EN8"),
            "bar_diameter": cell(40.0),
            "overall_length": cell(30.0),
        },
        "features": [
            feat("od", diameter=20.0, length=10.0),
            feat("od", diameter=35.0, length=20.0),
        ],
    }
    s = setup()
    s["general"]["part_off"] = "no"
    # a cut blank turned over its full length would run into the chuck jaws: refused
    r = gen(data, s)
    assert any("Cut blank" in x for x in r.problems)
    # from bar, with a part-off, the same shaft is fine
    s["general"]["part_off"] = "yes"
    r = gen(data, s)
    assert r.problems == []
    assert [o["key"] for o in r.operations] == ["rough", "finish", "part"]
    assert "G1X-1.6F0.2" in r.text  # face past centre by the 0.8 nose radius


def test_fmt_always_has_a_decimal_point() -> None:
    assert [fmt(v) for v in (45.2, 0, -0.0, -31, 0.0004, 1.23456)] == [
        "45.2",
        "0.0",
        "0.0",
        "-31.0",
        "0.0",
        "1.235",
    ]


# ------------------------------------------------------------------ proven programs


def _trusted() -> list[tuple[str, int | None, str]]:
    folder = REPO / "samples" / "programs"
    return [(p.name, None, p.read_bytes().decode()) for p in sorted(folder.glob("O0*"))]


def test_values_read_from_proven_programs_with_their_source() -> None:
    pd = proven_data(_trusted())
    rough = pd.suggest(("od_rough",), "depth_of_cut")
    assert rough and rough["value"] == 1.0 and "O0004 line 30" in rough["note"]
    peck = pd.suggest(("drill",), "peck")
    assert peck and peck["value"] in (3.0, 5.0)
    width = pd.suggest(("parting",), "width")
    assert width and width["value"] == 3.0 and "O0001 line 75" in width["note"]
    assert pd.suggest(("thread",), "rpm") is None  # no proven thread: never invented
    c = clearance(pd.blocks)
    assert c and c.value == 2.0
    d = spindle_direction(pd.blocks)
    assert d and d.value == "M4"


def test_tool_kind_comes_from_the_comment_not_the_t_code() -> None:
    pd = proven_data(_trusted())
    kinds = {(b.program, b.tool_code, b.comment): b.kind for b in pd.blocks}
    assert kinds[("O0001", "T0101", "32.0 UDRILL")] == "drill"
    assert kinds[("O0002", "T0101", "STOPPER")] == "stopper"
    assert kinds[("O0003", "T0101", "BORE FIN 12MM CCMT")] == "bore"
    o4 = next(b for b in pd.blocks if b.program == "O0004" and b.comment == "WMNG FACEING ROUGH")
    assert extract(o4)["retract"].value == 0.5


# ------------------------------------------------------------------ API


@pytest.fixture
def lmw(settings: Settings, db: Session) -> Machine:
    seed_demo_lmw(db, settings)
    m = db.scalar(select(Machine).where(Machine.key == "lmw-lathe-1"))
    assert m is not None
    for i, t in enumerate(TOOLS, start=1):
        db.add(
            Tool(
                machine_id=m.id,
                station=i,
                tool_code=t.tool_code,
                description=t.description,
                nose_radius=t.nose_radius,
                tool_type=t.tool_type,
            )
        )
    db.commit()
    return m


def _table(db: Session, confirmed: bool = True) -> FeatureTable:
    data = sleeve()
    ft = FeatureTable(
        part_number="TEST-1",
        drawing_ref="test.pdf",
        source="manual",
        data=data,
        status="confirmed" if confirmed else "draft",
        confirmed_hash=data_hash(data) if confirmed else None,
    )
    db.add(ft)
    db.commit()
    return ft


def test_plan_prefills_from_proven_programs(
    client: TestClient, db: Session, lmw: Machine, make_user: UserFactory
) -> None:
    ft = _table(db)
    h = headers_for(make_user(Role.PROGRAMMER))
    r = client.get(f"/api/generator/plan?feature_table_id={ft.id}&machine_id={lmw.id}", headers=h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["proven_programs"] == [
        "O0001",
        "O0002",
        "O0003",
        "O0003_3227C07701",
        "O0003_3227C07701_FULL",
        "O0004",
        "O0009",
    ]
    ops = {o["key"]: o for o in body["operations"]}
    assert ops["thread"]["needed"] and ops["bore"]["needed"]
    gen_params = {p["key"]: p["suggestion"] for p in ops["general"]["params"]}
    assert gen_params["clearance"]["value"] == 2.0
    # no proven program for this part: made from bar and parted off, marked as a standard value
    assert gen_params["part_off"]["value"] == "yes"
    assert gen_params["part_off"]["source"] == "standard"
    assert ops["drill"]["tool_suggestion"]["value"] == "T0101"
    thread = {p["key"]: p["suggestion"] for p in ops["thread"]["params"]}
    # no proven thread program: a standard value, labelled as such
    assert thread["first_depth"] == {
        "value": 0.3,
        "source": "standard",
        "note": "common shop value (not found in your programs): check at the machine",
    }


def test_preview_save_approve_flow(
    client: TestClient, db: Session, lmw: Machine, make_user: UserFactory
) -> None:
    ft = _table(db)
    prog = headers_for(make_user(Role.PROGRAMMER))
    body = {
        "feature_table_id": ft.id,
        "machine_id": lmw.id,
        "program_number": 1001,
        "title": "SLEEVE",
        "setup": setup(),
    }
    r = client.post("/api/generator/preview", json=body, headers=prog)
    assert r.status_code == 200 and r.json()["ok"], r.text
    assert r.json()["validation"]["ok"] is True
    assert r.json()["toolpath"]["segments"]
    # Finished shape for the 3D simulation's compare with the drawing.
    dwg = r.json()["drawing"]
    assert dwg["length"] > 0 and dwg["od"]
    assert all(s["z_back"] < s["z_front"] <= 0 for s in dwg["od"])

    r = client.post("/api/generator/programs", json=body, headers=prog)
    assert r.status_code == 201, r.text
    p = db.get(Program, r.json()["program_id"])
    assert p is not None and p.status == "draft" and p.source == "generator"
    assert p.part_number == "TEST-1"
    db.refresh(lmw)
    assert lmw.generator_defaults["finish"]["rpm"] == 2500
    assert db.scalar(select(AuditLog).where(AuditLog.action == "program_generate"))

    # the next plan offers the saved setup first
    plan = client.get(
        f"/api/generator/plan?feature_table_id={ft.id}&machine_id={lmw.id}", headers=prog
    ).json()
    general = next(o for o in plan["operations"] if o["key"] == "general")
    part_off = next(x for x in general["params"] if x["key"] == "part_off")["suggestion"]
    assert part_off["value"] == "yes" and part_off["source"] == "last saved"
    assert part_off["note"].startswith("last saved for part TEST-1")
    assert lmw.generator_defaults["parts"]["TEST-1"]["general"]["part_off"] == "yes"

    # another part on the same machine: cutting values carry over, facts about TEST-1 do not
    other = FeatureTable(part_number="TEST-2", data=ft.data, status="draft")
    db.add(other)
    db.commit()
    plan = client.get(
        f"/api/generator/plan?feature_table_id={other.id}&machine_id={lmw.id}", headers=prog
    ).json()
    ops = {o["key"]: o for o in plan["operations"]}
    sug = {p["key"]: p["suggestion"] for p in ops["general"]["params"]}
    # bar or cut blank is a fact about the part, never carried over from TEST-1: the standard
    # value (from bar) is offered instead, labelled as such
    assert sug["part_off"]["source"] == "standard"
    finish = {p["key"]: p["suggestion"] for p in ops["finish"]["params"]}
    assert finish["rpm"]["value"] == 2500 and finish["rpm"]["source"] == "last saved"

    r = client.post(f"/api/programs/{p.id}/approve", headers=prog)
    assert r.status_code == 200 and r.json()["status"] == "approved"


def test_save_refuses_unconfirmed_table(
    client: TestClient, db: Session, lmw: Machine, make_user: UserFactory
) -> None:
    ft = _table(db, confirmed=False)
    body = {
        "feature_table_id": ft.id,
        "machine_id": lmw.id,
        "program_number": 1001,
        "setup": setup(),
    }
    h = headers_for(make_user(Role.PROGRAMMER))
    assert client.post("/api/generator/preview", json=body, headers=h).json()["table_problem"]
    r = client.post("/api/generator/programs", json=body, headers=h)
    assert r.status_code == 409 and "not confirmed" in r.json()["detail"]


def test_save_refuses_a_number_used_by_another_part(
    client: TestClient, db: Session, lmw: Machine, make_user: UserFactory
) -> None:
    ft = _table(db)
    body = {"feature_table_id": ft.id, "machine_id": lmw.id, "program_number": 1, "setup": setup()}
    r = client.post(
        "/api/generator/programs", json=body, headers=headers_for(make_user(Role.PROGRAMMER))
    )
    assert (
        r.status_code == 409 and "O0001 is already used for part 3773480M01" in r.json()["detail"]
    )


# ------------------------------------------------------------------ drawings

PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


def test_upload_and_view_drawing(client: TestClient, make_user: UserFactory) -> None:
    eng = headers_for(make_user(Role.ENGINEER))
    r = client.post(
        "/api/drawings",
        data={"part_number": "TEST-1"},
        files={"file": ("part.pdf", PDF, "application/octet-stream")},
        headers=eng,
    )
    assert r.status_code == 201, r.text
    d = r.json()
    assert d["content_type"] == "application/pdf" and d["size"] == len(PDF)
    listed = client.get("/api/drawings?part_number=TEST-1", headers=eng).json()
    assert [x["id"] for x in listed] == [d["id"]]
    f = client.get(f"/api/drawings/{d['id']}/file", headers=eng)
    assert f.status_code == 200 and f.content == PDF
    assert f.headers["content-type"] == "application/pdf"
    assert f.headers["x-content-type-options"] == "nosniff"


def test_drawing_type_comes_from_the_bytes(client: TestClient, make_user: UserFactory) -> None:
    eng = headers_for(make_user(Role.ENGINEER))
    r = client.post(
        "/api/drawings",
        data={"part_number": "X"},
        files={"file": ("evil.pdf", b"MZ\x90\x00not a pdf", "application/pdf")},
        headers=eng,
    )
    assert r.status_code == 415


# ------------------------------------------------------------------ company library, real machines


def test_library_is_reference_only_never_matched_to_a_part(
    client: TestClient, make_user: UserFactory
) -> None:
    h = headers_for(make_user(Role.ENGINEER))
    every = [p["name"] for p in client.get("/api/generator/library", headers=h).json()]
    assert "O0001" in every
    # a part number does not pick out "its" program: nothing is matched to a part
    r = client.get("/api/generator/library?part_number=3773480M01", headers=h)
    assert [p["name"] for p in r.json()] == every
    body = {"machine_id": 1, "part_number": "3773480M01"}
    assert client.post("/api/generator/library/O0001/use", json=body, headers=h).status_code in (
        404,
        405,
    )


def test_send_is_blocked_while_the_control_is_not_confirmed(db: Session, lmw: Machine) -> None:
    from app.services.approval import approval_problem

    p = db.scalar(select(Program).where(Program.machine_id == lmw.id))
    assert p is not None and approval_problem(db, p, lmw) is None
    lmw.controller = ""
    assert "not confirmed" in (approval_problem(db, p, lmw) or "")


# ------------------------------------------------------------------ uploads go to the AI reader


def _upload(client: TestClient, h: dict[str, str], part: str, content: bytes) -> Any:
    return client.post(
        "/api/drawings",
        data={"part_number": part},
        files={"file": ("d.pdf", content, "application/pdf")},
        headers=h,
    )


def _empty_table(client: TestClient, h: dict[str, str], part: str) -> int:
    r = client.post("/api/feature-tables", json={"part_number": part}, headers=h)
    assert r.status_code == 201, r.text
    return int(r.json()["id"])


def test_a_drawing_recorded_before_is_not_filled_from_stored_values(
    client: TestClient, make_user: UserFactory
) -> None:
    """Even a part whose values are on record is left to the AI reader (off in tests)."""
    eng = headers_for(make_user(Role.ENGINEER))
    tid = _empty_table(client, eng, "3773480M01")
    r = _upload(client, eng, "3773480M01", PDF)
    assert r.status_code == 201 and r.json()["autofill"] is None
    t = client.get(f"/api/feature-tables/{tid}", headers=eng).json()
    assert t["source"] != "known_drawing"
    cells = list(t["data"]["header"].values()) + [
        c for f in t["data"]["features"] for c in f["fields"].values()
    ]
    assert all(c["value"] in (None, "") for c in cells)
    assert client.get("/api/drawings/known?part_number=3773480M01", headers=eng).status_code in (
        404,
        405,
    )


def test_unknown_drawing_fills_nothing(client: TestClient, make_user: UserFactory) -> None:
    eng = headers_for(make_user(Role.ENGINEER))
    _empty_table(client, eng, "NEW-PART")
    r = _upload(client, eng, "NEW-PART", PDF)
    assert r.json()["autofill"] is None


def _setup_from_plan(plan: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for op in plan["operations"]:
        row: dict[str, Any] = {}
        if op["tool_suggestion"]:
            row["tool_code"] = op["tool_suggestion"]["value"]
        for prm in op["params"]:
            if prm["suggestion"]:
                row[prm["key"]] = prm["suggestion"]["value"]
        out[op["key"]] = row
    return out


def test_3773480m01_generates_with_no_questions_on_a_real_machine(
    client: TestClient, settings: Settings, db: Session, make_user: UserFactory
) -> None:
    """A full table on a real machine with no tool list: nothing left to ask, and nothing taken
    from a stored program for the part."""
    from app.ai.known_drawings import find_known, load_known
    from app.seed import run_seed

    run_seed(settings, db)
    m = db.scalar(select(Machine).where(Machine.key == "lmw-lx20tl3-l110-00542"))
    assert m is not None and not m.tools  # real machine, nothing entered yet
    known = find_known(
        load_known(REPO / "samples" / "drawings" / "known_drawings.json"), part_number="3773480M01"
    )
    assert known is not None
    ft = FeatureTable(part_number="3773480M01", data=known.table_data(), status="draft")
    db.add(ft)
    db.commit()
    h = headers_for(make_user(Role.PROGRAMMER))
    plan = client.get(
        f"/api/generator/plan?feature_table_id={ft.id}&machine_id={m.id}", headers=h
    ).json()
    assert plan["geometry_problems"] == []
    missing = [
        f"{o['key']}.{p['key']}"
        for o in plan["operations"]
        if o["needed"]
        for p in o["params"]
        if p["suggestion"] is None
    ]
    assert missing == []
    body = {
        "feature_table_id": ft.id,
        "machine_id": m.id,
        "program_number": plan["program_number"],
        "setup": _setup_from_plan(plan),
    }
    r = client.post("/api/generator/preview", json=body, headers=h).json()
    assert r["ok"], r["problems"]
    assert r["validation"]["errors"] == []
    text = r["text"]
    assert "O0001" not in text  # no stored program is used
    assert "G1X44.4Z-2.0" in text  # drawing OD 44.45 0/-0.1, cut at its middle 44.40
    first, second = text.split("(2ND OPN - PART TURNED AROUND, Z0 = FINISHED BACK FACE)")
    assert "SEARCH N6" in first and first.rstrip().endswith("M00(TURN PART AROUND)")
    # back end: 2 x 15 deg chamfers on OD and bore, one finishing pass each
    back = "\n".join(nof(second))
    assert "G1X44.4Z-2.0\nG1Z-4.0" in back and "G1X34.87Z-2.0\nG1Z-5.0" in back
    assert "G71" not in second  # nothing to rough: the first clamping finished both diameters
    assert second.rstrip().endswith("M30\n%")
    assert r["controller_problem"] is None  # FANUC 0i-TF, confirmed for all lathes


def test_upload_refuses_a_drawing_named_for_another_part(
    client: TestClient, make_user: UserFactory
) -> None:
    eng = headers_for(make_user(Role.ENGINEER))
    _empty_table(client, eng, "3773480M01")
    _empty_table(client, eng, "1627C00501")  # only parts created here count
    r = client.post(
        "/api/drawings",
        data={"part_number": "3773480M01"},
        files={"file": ("1627C00501 SLEEVE.pdf", PDF, "application/pdf")},
        headers=eng,
    )
    assert r.status_code == 409 and "is for part 1627C00501" in r.json()["detail"]
    ok = client.post(
        "/api/drawings",
        data={"part_number": "3773480M01"},
        files={"file": ("3773480M01 SLEEVE 4WD.pdf", PDF, "application/pdf")},
        headers=eng,
    )
    assert ok.status_code == 201


KNOWN_JSON = REPO / "samples" / "drawings" / "known_drawings.json"


def _plan_and_preview(
    client: TestClient, db: Session, h: dict[str, str], part: str, machine: Machine
) -> tuple[dict[str, Any], dict[str, Any]]:
    from app.ai.known_drawings import find_known, load_known

    k = find_known(load_known(KNOWN_JSON), part_number=part)
    assert k is not None
    ft = FeatureTable(part_number=k.part_number, data=k.table_data(), status="draft")
    db.add(ft)
    db.commit()
    plan = client.get(
        f"/api/generator/plan?feature_table_id={ft.id}&machine_id={machine.id}", headers=h
    ).json()
    body = {
        "feature_table_id": ft.id,
        "machine_id": machine.id,
        "program_number": 1000,
        "setup": _setup_from_plan(plan),
    }
    return plan, client.post("/api/generator/preview", json=body, headers=h).json()


@pytest.mark.parametrize(
    "part", ["3773480M01", "1816C01001", "1627C00501", "3216C11701", "832100172", "3227C07701"]
)
def test_every_known_lathe_drawing_generates_with_nothing_to_ask(
    client: TestClient, settings: Settings, db: Session, make_user: UserFactory, part: str
) -> None:
    from app.seed import run_seed

    run_seed(settings, db)
    m = db.scalar(select(Machine).where(Machine.key == "lmw-smarturn-55-04927"))
    assert m is not None
    plan, r = _plan_and_preview(client, db, headers_for(make_user(Role.PROGRAMMER)), part, m)
    assert plan["geometry_problems"] == []
    part_off = next(
        p["suggestion"]["value"]
        for o in plan["operations"]
        if o["key"] == "general"
        for p in o["params"]
        if p["key"] == "part_off"
    )
    missing = [
        f"{o['key']}.{p['key']}"
        for o in plan["operations"]
        if o["needed"] and not (o["key"] == "part" and part_off == "no")
        for p in o["params"]
        if p["suggestion"] is None
    ]
    assert missing == []
    assert r["ok"], r["problems"]
    assert r["validation"]["errors"] == []


def test_cuts_to_the_middle_of_the_tolerance_like_the_proven_programs(
    client: TestClient, settings: Settings, db: Session, make_user: UserFactory
) -> None:
    from app.seed import run_seed

    run_seed(settings, db)
    m = db.scalar(select(Machine).where(Machine.key == "lmw-smarturn-55-04927"))
    assert m is not None
    _, r = _plan_and_preview(client, db, headers_for(make_user(Role.PROGRAMMER)), "1627C00501", m)
    text = r["text"]
    assert "N100G0X27.42" in text  # 27.46 0/-0.08 -> 27.42, as O0003 line 62
    assert "N300G0X25.59" in text  # 25.55 +0.08/0 -> 25.59 (O0003: X25.6)


# ---------------------------------------------------------------- second clamping (turn around)

SECOND_SIDE = {
    # part: (unused, lines in the 2nd clamping); worked out from the table alone
    "3773480M01": (None, ["G1X44.4Z-2.0", "G1Z-4.0", "G1X34.87Z-2.0", "G1Z-5.0"]),
    # flare D28.7, 33 deg, blended R2.4 into the bore
    "1816C01001": (None, ["N700G0X28.7", "G1X26.324Z-1.829", "G2X25.55Z-3.136R2.4"]),
    # 33 deg cone from D29.5 into the 25.0 bore
    "1627C00501": (None, ["N700G0X29.5", "G1X25.0Z-3.465", "G1Z-10.0"]),
    # cut blanks: back OD and bore lengths from the drawing
    "832100172": (None, ["G1X34.6Z-1.0", "G1Z-9.0"]),
    "3216C11701": (None, ["G1Z-20.0", "G1X19.0Z-0.5", "G1Z-36.5"]),
}


@pytest.mark.parametrize("part", sorted(SECOND_SIDE))
def test_second_clamping_matches_the_drawing(
    client: TestClient, settings: Settings, db: Session, make_user: UserFactory, part: str
) -> None:
    from app.seed import run_seed

    run_seed(settings, db)
    m = db.scalar(select(Machine).where(Machine.key == "lmw-smarturn-55-04927"))
    assert m is not None
    _, r = _plan_and_preview(client, db, headers_for(make_user(Role.PROGRAMMER)), part, m)
    assert r["ok"], r["problems"]
    assert r["validation"]["errors"] == []
    first, second = r["text"].split("(2ND OPN - PART TURNED AROUND, Z0 = FINISHED BACK FACE)")
    part_off, back_lines = SECOND_SIDE[part]
    if part_off:
        assert part_off in first.splitlines()
    lines = nof(second)
    for want in back_lines:
        assert want in lines, (want, second)
    # the operator restarts at the second clamping's first block by sequence search
    n = first.split("SEARCH N")[1].split(")")[0]
    assert lines[1].startswith(f"N{n}(")
    assert first.rstrip().endswith("M00(TURN PART AROUND)") and second.rstrip().endswith("%")
    plot = backplot(r["text"])
    assert {s.op for s in plot.segments} == {1, 2}  # drawn as two operations


def _side_table(*features: dict[str, Any]) -> dict[str, Any]:
    def cell(v: Any) -> dict[str, Any]:
        return {"ai": None, "value": v, "confirmed": True}

    return {
        "header": {
            "material_grade": cell("EN8"),
            "bar_diameter": cell(40.0),
            "overall_length": cell(20.0),
        },
        "features": [
            {"type": f["type"], "fields": {k: cell(v) for k, v in f.items() if k != "type"}}
            for f in features
        ],
    }


def test_cone_geometry_blends_tangentially() -> None:
    from app.gcode.generator import Corner

    # O0002 N7: D28.7, 33 deg, R2.4 tangent into D24.0 -> X24.774 Z-3.022, then X24.0 Z-4.33
    x1, z1, x2, z2 = Corner(cone=(28.7, 33.0, 2.4)).cone_points(24.0, 0.0)
    assert (round(x1, 3), round(z1, 3), x2, round(z2, 2)) == (24.774, -3.022, 24.0, -4.33)


@pytest.mark.parametrize(
    ("features", "problem"),
    [
        ([{"type": "flip"}, {"type": "flip"}], "only be used once"),
        (
            [{"type": "flip"}, {"type": "groove", "diameter": 45.0, "width": 3.0, "position": 2.0}],
            "Only outside (OD) grooves are made",
        ),
        (
            [
                {"type": "drill", "diameter": 20.0, "depth": 20.0},
                {"type": "flip"},
                {"type": "bore", "diameter": 18.0, "depth": 5.0},
            ],
            "smaller than the hole",
        ),
        (
            # too small for any drill to leave stock for the boring bar
            [{"type": "flip"}, {"type": "bore", "diameter": 4.0, "depth": 5.0}],
            "needs a hole to start from",
        ),
        (
            [
                {"type": "drill", "diameter": 20.0, "depth": 20.0},
                {"type": "flip"},
                {"type": "cone", "diameter": 22.0, "angle": 30.0, "radius": 0.0},
                {"type": "bore", "diameter": 24.0, "depth": 5.0},
            ],
            "mouth must be bigger",
        ),
        (
            [
                {"type": "drill", "diameter": 20.0, "depth": 20.0},
                {"type": "flip"},
                {"type": "cone", "diameter": 30.0, "angle": 33.0, "radius": 20.0},
                {"type": "bore", "diameter": 24.0, "depth": 5.0},
            ],
            "blend radius R20 is too big",
        ),
        (
            [{"type": "flip"}, {"type": "od", "diameter": 30.0, "length": 25.0}],
            "back OD lengths add up",
        ),
    ],
)
def test_bad_second_clamping_is_refused(features: list[dict[str, Any]], problem: str) -> None:
    geo, problems = read_geometry(_side_table(*features))
    assert geo is None and any(problem in p for p in problems), problems


def test_back_side_without_features_faces_to_length() -> None:
    geo, problems = read_geometry(
        _side_table({"type": "drill", "diameter": 20.0, "depth": 25.0}, {"type": "flip"})
    )
    assert problems == [] and geo is not None and geo.back is not None
    assert "back" in geo.needed_ops(True)
    assert any("faced to length only" in n for n in geo.notes)


def test_proven_program_tool_path_for_comparison(
    client: TestClient, make_user: UserFactory
) -> None:
    h = headers_for(make_user(Role.OPERATOR))
    r = client.get("/api/generator/library/O0001/toolpath", headers=h)
    assert r.status_code == 200
    segs = r.json()["segments"]
    assert {s["op"] for s in segs} == {1, 2}  # both clampings, as the generated program
    assert client.get("/api/generator/library/O9999/toolpath", headers=h).status_code == 404


def test_edited_program_is_checked_then_saved_as_a_new_version(
    client: TestClient, db: Session, lmw: Machine, make_user: UserFactory
) -> None:
    """Editing on screen: live check (nothing saved), then accept saves v2 on top of v1."""
    eng = headers_for(make_user(Role.ENGINEER))
    ft = _table(db)
    body = {
        "feature_table_id": ft.id,
        "machine_id": lmw.id,
        "program_number": 1003,
        "setup": setup(),
    }
    text = client.post("/api/generator/preview", json=body, headers=eng).json()["text"]
    edited = text.replace("M30", "M30", 1).replace("G97S", "G97 S", 1)
    r = client.post(
        "/api/generator/check", json={"machine_id": lmw.id, "text": edited}, headers=eng
    )
    assert r.status_code == 200
    assert r.json()["validation"]["errors"] == [] and r.json()["toolpath"]["segments"]
    bad = client.post(
        "/api/generator/check", json={"machine_id": lmw.id, "text": text + "G13Z1.0\n"}, headers=eng
    ).json()
    assert bad["validation"]["errors"]  # an unknown G code is caught before anything is saved
    assert db.scalar(select(Program).where(Program.program_number == 1003)) is None

    v1 = client.post("/api/generator/programs", json=body, headers=eng).json()["program_id"]
    r = client.put(f"/api/programs/{v1}/text", json={"text": edited}, headers=eng)
    assert r.status_code == 200, r.text
    v2 = r.json()
    assert v2["version"] == 2 and "edited from v1 by" in v2["source_note"]
    assert client.post(f"/api/programs/{v2['id']}/approve", headers=eng).status_code == 200
    op = headers_for(make_user(Role.OPERATOR))
    r = client.post("/api/generator/check", json={"machine_id": lmw.id, "text": text}, headers=op)
    assert r.status_code == 403  # operators run programs, they do not edit them


def test_boss_suction_pipe_drawing_and_program_match() -> None:
    """3227C07701: the uploaded drawing autofills, and O0003 for it is in the library under a
    file name of its own (the shop reuses the O-number O0003 for another part)."""
    from app.ai.known_drawings import find_known, load_known
    from app.gcode.generator import read_geometry
    from app.services.program_library import load_library, match_part

    pdf = "afae912b517962a21589fd17a4d8cf714879d5b8f8be51b3c5616bcef21df2b8"
    k = find_known(load_known(KNOWN_JSON), sha256=pdf)
    assert k is not None and k.part_number == "3227C07701"
    assert k.header["overall_length"] == 62.0 and k.header["material_grade"] == "EN3A / EN3B"
    geo, problems = read_geometry(k.table_data())
    assert problems == [] and geo is not None
    assert [s.dia for s in geo.od] == [22.22, 30.9]  # D31 0/-0.2 cut at the middle
    lib = load_library(REPO / "samples" / "programs")
    matches = match_part(lib, "3227C07701")
    assert [p.name for p in matches] == ["O0003_3227C07701", "O0003_3227C07701_FULL"]
    # The program offered for this part is N4-N8 only: what the machine runs after M99P4.
    first = matches[0].text
    assert "N4(CENTER)" in first and "N8(3MM GROOVE)" in first
    assert "N3(" not in first and "N9(" not in first and "M99" not in first
    assert [p.name for p in match_part(lib, "1627C00501")] == ["O0003"]


def core_pin() -> dict[str, Any]:
    """A tapered core pin like Wo-1047 (tip first): tapers, a chamfer, a parallel and a head."""
    return {
        "header": {
            "material_grade": cell("H13"),
            "bar_diameter": cell(32.0),
            "overall_length": cell(80.0),
        },
        "features": [
            feat("face", position=0.0, tol_plus=0.0, tol_minus=-0.02),
            feat(
                "taper",
                diameter_start=3.4,
                diameter_end=3.5,
                length=3.48,
                angle=1.0,
                tol_plus=0.0,
                tol_minus=0.0,
            ),
            feat(
                "taper",
                diameter_start=8.35,
                diameter_end=8.53,
                length=8.04,
                angle=0.64,
                tol_plus=0.0,
                tol_minus=0.0,
            ),
            feat("chamfer", size=1.0, angle=45.0, tol_plus=0.0, tol_minus=0.0),
            feat(
                "taper",
                diameter_start=16.3,
                diameter_end=21.3,
                length=45.48,
                angle=3.14,
                tol_plus=0.0,
                tol_minus=-0.02,
            ),
            feat("od", diameter=21.3, length=15.0, tol_plus=0.0, tol_minus=-0.02),
            feat("od", diameter=27.0, length=8.0, tol_plus=0.0, tol_minus=-0.1),
        ],
    }


def test_tapers_are_cut_as_straight_lines_to_the_end_diameter() -> None:
    r = gen(core_pin())
    assert r.problems == [], r.problems
    lines = nof(r.text)
    # finishing contour: the tip taper runs from X3.4 at Z0 to X3.5 at Z-3.48 in one G1
    assert "G1X3.5Z-3.48" in lines
    assert "G1X8.53Z-11.52" in lines
    # a chamfer on a taper's front corner ends on the taper line, then the taper continues
    i = lines.index("G1X14.29")  # 16.29 front (mid-tolerance) less 2 x 1.0 chamfer
    assert lines[i + 1] == "G1X16.4Z-12.52"  # on the taper line, 1.0 behind its front
    assert lines[i + 2] == "G1X21.29Z-57.0"
    # the parallel carries on at the taper's end size, then the head
    assert lines[i + 3 : i + 6] == ["G1X21.29", "G1Z-72.0", "G1X26.95"]
    v = validate(r.text, MachineContext({t.tool_code for t in TOOLS}, None, 3000))
    assert v.errors == []


def test_a_parallel_at_the_taper_end_size_continues_it_without_a_step() -> None:
    # Wo-1047: the 2° taper ends at nominal Ø21.30 (no tolerance: cut 21.3), the parallel is
    # Ø21.30 0/-0.02 (cut 21.29). The taper ends at 21.29, the parallel carries on.
    data = core_pin()
    data["features"][4]["fields"]["tol_minus"] = cell(0.0)  # taper itself untoleranced
    r = gen(data)
    assert r.problems == [], r.problems
    lines = nof(r.text)
    i = lines.index("G1X21.29Z-57.0")
    assert lines[i + 1 : i + 3] == ["G1X21.29", "G1Z-72.0"]


def test_taper_checks() -> None:
    data = core_pin()
    data["features"][1] = feat(
        "taper",
        diameter_start=3.5,
        diameter_end=3.4,
        length=3.48,
        angle=1.0,
        tol_plus=0.0,
        tol_minus=0.0,
    )
    geo, problems = read_geometry(data)
    assert geo is None and any("must grow toward the chuck" in x for x in problems)
    # an angle that does not match the diameters is a note for the engineer, not a stop
    data = core_pin()
    data["features"][2]["fields"]["angle"] = cell(0.75)
    geo, problems = read_geometry(data)
    assert problems == [] and geo is not None
    assert any("0.75° per side does not match" in n for n in geo.notes)


def test_a_new_part_on_a_machine_with_no_tool_list_needs_nothing_typed(
    client: TestClient, settings: Settings, db: Session, make_user: UserFactory
) -> None:
    """Wo-1047-like tapered pin: no proven program, machine tool list empty. Every setting is
    filled (standard turret, part off from bar, standard values) and the program generates."""
    from app.seed import run_seed

    run_seed(settings, db)
    m = db.scalar(select(Machine).where(Machine.key == "lmw-lx20tl3-l110-00542"))
    assert m is not None and not m.tools
    m.controller = "FANUC 0i-TF"
    data = core_pin()
    ft = FeatureTable(
        part_number="WO-1047-TEST",
        data=data,
        status="confirmed",
        confirmed_hash=data_hash(data),
    )
    db.add(ft)
    db.commit()
    h = headers_for(make_user(Role.PROGRAMMER))
    plan = client.get(
        f"/api/generator/plan?feature_table_id={ft.id}&machine_id={m.id}", headers=h
    ).json()
    empty = [
        f"{o['key']}.{p['key']}"
        for o in plan["operations"]
        if o["needed"]
        for p in o["params"]
        if p["suggestion"] is None
    ] + [
        o["key"]
        for o in plan["operations"]
        if o["needed"] and o["tool_types"] and not o["tool_suggestion"]
    ]
    assert empty == []
    rough = next(o for o in plan["operations"] if o["key"] == "rough")
    assert rough["tool_suggestion"]["source"].startswith("standard turret")
    body = {
        "feature_table_id": ft.id,
        "machine_id": m.id,
        "program_number": plan["program_number"],
        "setup": _setup_from_plan(plan),
    }
    r = client.post("/api/generator/preview", json=body, headers=h).json()
    assert r["ok"], r["problems"]
    assert r["validation"]["errors"] == []
    assert "G1X21.29Z-57.0" in r["text"]  # the 2° taper, cut as one line


def test_a_bore_with_no_drill_on_the_drawing_gets_a_standard_drill() -> None:
    """Drawings show only the finished bore: the generator picks the drill itself (never from a
    stored program for the part), leaving 2 mm on the diameter to bore."""
    from app.gcode.generator import standard_drill

    assert standard_drill(25.0, 30.0, 30.0) == (23.0, 37.9)  # through: length + point + 1
    assert standard_drill(20.3, 12.0, 30.0) == (18.0, 17.4)  # blind: depth + point
    assert standard_drill(4.0, 5.0, 30.0) is None  # too small to drill and bore
    data = sleeve()
    data["features"] = [f for f in data["features"] if f["type"] != "drill"]
    geo, problems = read_geometry(data)
    assert problems == [] and geo is not None
    assert any("standard choice" in n for n in geo.notes)


def boss_suction_pipe() -> dict[str, Any]:
    """3227C07701: spigot Ø22.22 x 34, body Ø31 x 27, flange Ø38 x 6, bore Ø19 through; an
    O-ring groove in the flange face (DETAIL-B: Ø31.88 outer, 3.94 wide -> Ø24.00, 2.79 deep)."""
    return {
        "header": {
            "material_grade": cell("EN3A"),
            "bar_diameter": cell(40.0),
            "overall_length": cell(67.0),
        },
        "features": [
            feat("drill", diameter=17.0, depth=70.0, tol_plus=0.0, tol_minus=0.0),
            feat("od", diameter=22.22, length=34.0, tol_plus=0.1, tol_minus=-0.1),
            feat("od", diameter=31.0, length=27.0, tol_plus=0.0, tol_minus=-0.2),
            feat("od", diameter=38.0, length=6.0, tol_plus=0.0, tol_minus=0.0),
            feat("bore", diameter=19.0, depth=67.0, tol_plus=0.2, tol_minus=-0.2),
            feat("flip"),
            feat(
                "face_groove",
                depth=2.79,
                outer_diameter=31.88,
                inner_diameter=24.0,
                tol_plus=0.13,  # DETAIL-B: 2.79 +0.13
                tol_minus=0.0,
            ),
        ],
    }


FACE_GROOVE_TOOL = ToolInfo("T0808", "face_groove", "FACE GROOVE 3MM", None)


def face_groove_setup() -> dict[str, dict[str, Any]]:
    s = setup()
    s["back"] = {"face_stock": 0.5}
    s["face_groove"] = {
        "tool_code": "T0808",
        "rpm": 600,
        "feed": 0.04,
        "width": 3.0,
        "peck": 1.0,
        "retract": 0.3,
        "ref_edge": "outer",
    }
    return s


def test_the_face_groove_is_cut_after_turning_the_part_around() -> None:
    """The groove is in the flange (back) face: first side turned, part turned around, then the
    axial blade pecks the ring with G74 leaving 0.1 on the walls and the bottom, and one finishing
    pass goes down the outer wall, across the bottom and out at the inner wall."""
    res = gen(boss_suction_pipe(), face_groove_setup(), tools=[*TOOLS, FACE_GROOVE_TOOL])
    assert res.text is not None, res.problems
    first, second = res.text.split("(2ND OPN - PART TURNED AROUND, Z0 = FINISHED BACK FACE)")
    assert "T0808" not in first  # nothing of the groove before the part is turned around
    lines = second.splitlines()
    i = lines.index("T0808")
    assert "FACE GROOVE 3MM" in lines[i - 3]  # the N-block comment names the blade
    # outer wall X31.88 (offset on the blade's outer edge), inner wall 24 + 2 x 3 = X30.0: the
    # rough plunges stay 0.1 off each wall (X31.68, X30.2) and the bottom (Z-2.755)
    assert "G0X31.68Z10.0M8" in lines and "G0Z2.0" in lines
    assert "G74R0.3" in lines
    assert "G74X30.2Z-2.755P740Q1000F0.04" in lines
    # finish to the middle of 2.79 +0.13 (the proven O0003 finishes at Z-2.85), dwell 1.5 turns
    # (600 rpm) in each bottom corner
    i = lines.index("G74X30.2Z-2.755P740Q1000F0.04")
    assert lines[i + 1 : i + 10] == [
        "G0Z2.0",
        "G0X31.88",
        "G0Z0.5",
        "G1Z-2.855F0.04",
        "G4X0.15",
        "G1X30.0",
        "G4X0.15",
        "G1Z0.5",
        "G0Z2.0",
    ]
    assert any("straight walls to Z-2.855" in n for n in res.notes)
    assert any(op["key"] == "face_groove" for op in res.operations)
    assert next(op for op in res.operations if op["key"] == "face_groove")["summary"].startswith(
        "2nd side: face groove Ø31.88/Ø24.0"
    )
    plot = backplot(res.text)
    assert not [w for w in plot.warnings if "G74" in w["message"]]
    bottoms = {
        round(2 * r, 2)
        for seg in plot.segments
        if seg.op == 2 and seg.kind == "feed"
        for z, r in seg.points
        if z <= -2.855 + 1e-6
    }
    assert bottoms == {31.88, 30.0}  # both plunges drawn to the full depth


def test_face_groove_checks() -> None:
    data = boss_suction_pipe()
    wide = face_groove_setup()
    wide["face_groove"]["width"] = 4.5  # wider than the 3.94 groove
    res = gen(data, wide, tools=[*TOOLS, FACE_GROOVE_TOOL])
    assert any("blade (4.5) is wider" in p for p in res.problems)
    res = gen(data, face_groove_setup())  # no face grooving tool on the machine
    assert any("T0808 is not in this machine's tool list" in p for p in res.problems)
    data["features"][-1]["fields"]["outer_diameter"] = cell(39.0)  # past the Ø38 flange
    res = gen(data, face_groove_setup(), tools=[*TOOLS, FACE_GROOVE_TOOL])
    assert any("not inside the back face" in p for p in res.problems)


def test_grooves_and_threads_after_turning_around_are_cut_in_the_second_clamping() -> None:
    """Measured from the back face: the groove and thread are cut after the part is turned."""
    data = sleeve()
    data["features"] = [
        *data["features"][:4],  # face, drill, chamfer, OD 30 x 15
        feat("od", diameter=45.0, length=25.0, tol_plus=0.0, tol_minus=-0.05),
        feat("flip"),
        feat("od", diameter=36.0, length=12.0, tol_plus=0.0, tol_minus=-0.05),
        feat("groove", diameter=40.0, width=3.0, position=15.0, tol_plus=0.0, tol_minus=0.0),
        feat("thread", size="M36", pitch=1.5, length=10.0, tol_class="6g"),
    ]
    s = setup()
    s["back"] = {"face_stock": 0.5}
    res = gen(data, s)
    assert res.text is not None, res.problems
    first, second = res.text.split("(2ND OPN - PART TURNED AROUND, Z0 = FINISHED BACK FACE)")
    assert "T0606" not in first and "T0707" not in first
    # groove 15 from the back face on the Ø45 left by side 1 (offset on the left edge: -15 - 3)
    # the groove is the insert's width: one plunge to size from 0.5 a side over the Ø44.975
    assert "G0Z-18.0\nG0X45.975\nG1X40.0F0.05\nG4X0.075\nG1X45.975\nG0X" in second
    # M36x1.5-6g on the back Ø36 step, pulling out over 0.8 lead (2 mm to the shoulder)
    assert "G76P010860Q50R0.05\nG76X34.054Z-11.2P920Q300F1.5" in second
    assert any(o["summary"].startswith("2nd side: 1 groove") for o in res.operations)


def test_a_back_groove_deeper_than_its_diameter_is_refused() -> None:
    data = sleeve()
    data["features"] = [
        *data["features"][:6],
        feat("flip"),
        feat("groove", diameter=46.0, width=3.0, position=2.0, tol_plus=0.0, tol_minus=0.0),
    ]
    s = setup()
    s["back"] = {"face_stock": 0.5}
    res = gen(data, s)
    assert res.text is None
    assert any("Back: Groove diameter 46" in p for p in res.problems)


ID_GROOVE_TOOL = ToolInfo("T0909", "id_groove", "BORE GROOVE 3MM", None)


def bore_groove_setup() -> dict[str, dict[str, Any]]:
    s = setup()
    s["back"] = {"face_stock": 0.5}
    s["id_groove"] = {
        "tool_code": "T0909",
        "rpm": 600,
        "feed": 0.03,
        "width": 3.0,
        "ref_edge": "left",
    }
    return s


def test_a_bore_groove_is_plunged_outwards_from_inside_the_bore() -> None:
    data = sleeve()
    data["features"].append(
        feat("bore_groove", diameter=28.0, width=3.0, position=20.0, tol_plus=0.1, tol_minus=0.0)
    )
    res = gen(data, bore_groove_setup(), tools=[*TOOLS, ID_GROOVE_TOOL])
    assert res.text is not None, res.problems
    lines = res.text.splitlines()
    i = lines.index("T0909")
    # in at X21.025 (0.5 a side inside the Ø22.025 bore it passes), out to Ø28.05 (mid tol)
    assert lines[i + 1 : i + 3] == ["G0X21.025Z10.0M8", "G0Z2.0"]
    body = "\n".join(lines[i:])
    # one plunge (the groove is the insert's width) with a dwell for a round bottom
    assert "G0Z-23.0\nG1X28.05F0.03\nG4X0.15\nG1X21.025\nG0Z2.0" in body
    assert res.text.index("T0909") > res.text.index("T0505")  # after the bore is finished
    assert any(o["key"] == "id_groove" for o in res.operations)


def test_a_bore_groove_after_turning_around_is_cut_from_the_back() -> None:
    data = sleeve()
    data["features"] = [
        *data["features"][:6],  # face, drill Ø20, OD 30 / 45
        feat("flip"),
        feat("bore_groove", diameter=24.0, width=3.0, position=5.0, tol_plus=0.0, tol_minus=0.0),
    ]
    # Ø20 x 45 to the tip: full size only to 39 (118° point), short of the 40 back face
    short = gen(data, bore_groove_setup(), tools=[*TOOLS, ID_GROOVE_TOOL])
    assert short.text is None
    assert any("cannot get in. Drill deeper (at least 46.009)" in p for p in short.problems)
    data["features"][1] = feat("drill", diameter=20.0, depth=50.0, tol_plus=0.1, tol_minus=0.0)
    res = gen(data, bore_groove_setup(), tools=[*TOOLS, ID_GROOVE_TOOL])
    assert res.text is not None, res.problems
    first, second = res.text.split("(2ND OPN - PART TURNED AROUND, Z0 = FINISHED BACK FACE)")
    assert "T0909" not in first
    assert (
        "G0X19.0Z10.0M8\nG0Z2.0" in second and "G0Z-8.0\nG1X24.0F0.03\nG4X0.15\nG1X19.0" in second
    )


def test_every_tool_comes_in_at_z10_then_to_the_clearance() -> None:
    """As every proven program: G0X..Z10.0 with the coolant, then Z2.0 (never straight to Z2)."""
    res = gen()
    assert res.text is not None, res.problems
    lines = res.text.splitlines()
    for i, ln in enumerate(lines):
        if ln.startswith("T") and ln[1:].isdigit():
            assert lines[i + 1].endswith("Z10.0M8"), lines[i : i + 3]
            assert lines[i + 2].startswith("G0Z"), lines[i : i + 3]


def test_the_program_ends_with_coolant_off_and_the_spindle_stopping_at_home() -> None:
    res = gen()
    assert res.text is not None, res.problems
    assert res.text.rstrip().endswith("M09\nG28U0W0M05\nM30\n%")
    assert "M05\nM09\nM30" not in res.text


def test_the_part_off_pecks_and_stops_inside_the_through_hole() -> None:
    """Sleeve: Ø50 bar, Ø20 drill 45 deep (to its tip) on a 40 part: the point starts at
    45 - 0.3 x 20 = 39, so at the cut (Z-40) the hole is 20 x (45 - 40) / 6 = 16.7 and the blade
    stops 2 mm inside it at X14.7 (not X0), pecking 2 mm with 0.5 back."""
    res = gen()
    assert res.text is not None, res.problems
    block = res.text.split("T0404\n")[1].split("G28U0W0")[0].splitlines()
    assert block[:4] == ["G0X54.0Z10.0M8", "G0Z2.0", "G0Z-43.0", "G1X48.0F0.05"]
    assert block[4:7] == ["X48.5", "X46.0", "X46.5"]
    # the last step breaks the part free at half feed
    assert block[block.index("G0X54.0") - 1] == "X14.7F0.025" and "X0.0" not in block
    assert all(float(x[1:].split("F")[0]) >= 14.7 for x in block if x.startswith("X"))


def test_a_solid_part_is_parted_off_to_the_centre() -> None:
    data = sleeve()
    # no drill, no bores (nor the chamfer on the first bore), no groove
    data["features"] = [f for i, f in enumerate(data["features"]) if i not in (1, 6, 7, 8, 9)]
    res = gen(data)
    assert res.text is not None, res.problems
    block = res.text.split("T0404\n")[1].split("G28U0W0")[0].splitlines()
    assert block[block.index("G0X54.0") - 1] == "X0.0F0.025"


def test_the_thread_starts_far_enough_out_for_the_spindle_sync() -> None:
    """M30 x 1.5 at 800 rpm: 800 x 1.5 / 1800 x 3.605 = 2.4, 3 pitches = 4.5 -> start 4.5 out."""
    res = gen()
    assert res.text is not None, res.problems
    assert "G0X34.0Z4.5" in res.text.splitlines()


def test_the_back_is_faced_from_outside_the_bar_size_stock() -> None:
    """The back-face stock left by the part-off was never turned: it is still the bar."""
    data = sleeve()
    data["features"] = [
        *data["features"][:6],
        feat("flip"),
        feat("bore_groove", diameter=24.0, width=3.0, position=5.0, tol_plus=0.0, tol_minus=0.0),
    ]
    data["features"][1] = feat("drill", diameter=20.0, depth=50.0, tol_plus=0.1, tol_minus=0.0)
    res = gen(data, bore_groove_setup(), tools=[*TOOLS, ID_GROOVE_TOOL])
    assert res.text is not None, res.problems
    second = res.text.split("(2ND OPN - PART TURNED AROUND, Z0 = FINISHED BACK FACE)")[1]
    lines = second.splitlines()
    i = lines.index("T0202")
    assert lines[i + 1] == "G0X54.0Z10.0M8"  # bar 50 + 2 x 2, not the finished Ø45 + 4


@pytest.mark.parametrize(
    ("dia", "problem"),
    [(21.0, "not bigger than the hole"), (46.0, "breaks through the outside")],
)
def test_a_bad_bore_groove_is_refused(dia: float, problem: str) -> None:
    data = sleeve()
    data["features"].append(
        feat("bore_groove", diameter=dia, width=3.0, position=20.0, tol_plus=0.0, tol_minus=0.0)
    )
    res = gen(data, bore_groove_setup(), tools=[*TOOLS, ID_GROOVE_TOOL])
    assert res.text is None
    assert any(problem in p for p in res.problems), res.problems


def test_a_back_bore_with_no_drill_on_the_drawing_drills_through_from_the_front() -> None:
    """832100172 sleeve: Ø30 bore from the front, a Ø35.5 counterbore from the back, no drill
    on the drawing. The first side drills right through (small enough for both bores), so the
    back boring bar has a hole to start from."""
    geo, problems = read_geometry(
        _side_table(
            {"type": "od", "diameter": 39.0, "length": 20.0},
            {"type": "bore", "diameter": 30.0, "depth": 15.0},
            {"type": "flip"},
            {"type": "bore", "diameter": 35.5, "depth": 5.0},
        )
    )
    assert problems == [] and geo is not None
    assert geo.drill == (28.0, 29.4)  # Ø28: 1 mm a side under the Ø30 bore; 20 + point + 1
    assert geo.through_hole() == 28.0
    assert any("through the part, so the second clamping can bore" in n for n in geo.notes)


def test_a_short_drill_from_the_drawing_gets_a_back_drill() -> None:
    geo, problems = read_geometry(
        _side_table(
            {"type": "drill", "diameter": 20.0, "depth": 10.0},
            {"type": "flip"},
            {"type": "bore", "diameter": 26.0, "depth": 8.0},
        )
    )
    assert problems == [] and geo is not None and geo.back is not None
    assert geo.back.drill == (20.0, 8.0)  # no bigger than the front hole; flat to the recess floor
    assert any("Second clamping: drill D20" in n for n in geo.notes)


def test_the_finishing_tool_faces_to_length() -> None:
    """The roughing tool leaves 0.2 on the face; the finishing tool faces Z0 (the length) at the
    finishing feed and backs off in Z before going out."""
    res = gen()
    assert res.text is not None, res.problems
    rough = res.text.split("T0202\n")[1].split("G71U")[0]
    assert "G0Z0.2\nG1X18.4F0.2" in rough and "G0Z0.0" not in rough
    fin = res.text.split("T0303\n")[1].split("G70")[0]
    assert "G0Z0.0\nG1X18.4F0.15\nG0Z2.0\nG0X54.0Z4.0\nG42G0X54.0Z2.0\n" in fin


def test_a_coarse_finishing_feed_is_reported() -> None:
    """Ra = f^2 / 32r: F0.3 on an R0.4 nose is about Ra 7.0, too rough for a finished OD."""
    s = setup()
    s["finish"]["feed"] = 0.3
    res = gen(s=s)
    assert res.text is not None, res.problems
    assert any("OD finish: F0.3" in n and "Ra 7.0" in n for n in res.notes), res.notes
    assert not any(n.startswith("OD finish") for n in gen().notes)  # F0.15: Ra 1.8, fine


def test_corners_are_finished_at_the_slower_corner_feed() -> None:
    """Chamfers and radii at 2/3 of the finishing feed (proven 3227C07701: F0.1 on corners,
    F0.15 on the straights); the next straight goes back to the finishing feed."""
    text = gen().text
    assert text is not None
    assert (
        "N100G0X27.975\nG1Z0.0F0.15\nG1X29.975Z-1.0F0.1\nG1Z-15.0F0.15\nG1X43.975\n"
        "G3X44.975Z-15.5R0.5F0.1\nG1Z-40.0F0.15\nN199G1X54.0\n" in text
    )


def test_threads_are_cut_to_the_middle_of_6g() -> None:
    """ISO 965 6g pitch diameter band, checked against ISO 965-2 to within 0.005 mm."""
    from app.gcode.generator import iso_external

    for d, pitch, top, bottom in (
        (6, 1.0, 5.324, 5.212),
        (10, 1.5, 8.994, 8.862),
        (12, 1.75, 10.829, 10.679),
        (16, 2.0, 14.663, 14.503),
        (20, 1.5, 18.994, 18.854),
        (30, 2.0, 28.663, 28.493),
    ):
        es, _, td2 = iso_external(d, pitch, "6g")
        d2 = d - 0.649519 * pitch
        assert abs(d2 + es - top) < 0.005 and abs(d2 + es - td2 - bottom) < 0.005, (d, pitch)


def test_an_untoleranced_thread_od_is_turned_to_the_6g_major() -> None:
    """M30x1.5 on an OD with no tolerance: turned to 30 - 0.0315 - 0.233/2 = 29.852."""
    data = sleeve()
    for f in data["features"]:
        if f["fields"].get("diameter", {}).get("value") == 30.0:
            f["fields"].pop("tol_plus", None)
            f["fields"].pop("tol_minus", None)
    res = gen(data)
    assert res.text is not None, res.problems
    assert "G1X29.852Z-1.0" in nof(res.text)
    thread = next(o for o in res.operations if o["key"] == "thread")
    assert "M30x1.5-6g" in thread["summary"] and "29.852" in thread["summary"]


def test_the_drawing_thread_class_is_used() -> None:
    """6h: no fundamental deviation, pitch dia mid band: X = 28.16 - 0.0748 = 28.085."""
    data = sleeve()
    data["features"][-1]["fields"]["tol_class"] = cell("6h")
    res = gen(data)
    assert res.text is not None, res.problems
    assert "G76X28.085Z-10.0P920Q300F1.5" in res.text
    data["features"][-1]["fields"]["tol_class"] = cell("")
    res = gen(data)
    thread = next(o for o in res.operations if o["key"] == "thread")
    assert "6g assumed" in thread["summary"] and "G76X28.054Z" in res.text


def _plain_sleeve() -> dict[str, Any]:
    """The sleeve without its groove and thread (they sit on the Ø30 step)."""
    data = sleeve()
    data["features"] = data["features"][:9]
    return data


def test_a_fillet_rounds_the_root_of_the_shoulder() -> None:
    """R2 where Ø30 meets the Ø45 shoulder: the Ø30 runs to 2 before the shoulder, a G2 (concave
    outside, as O0003's G02 X28.22 Z-34 R3) rounds up into it at the corner feed, then the
    shoulder carries on to the Ø45's own R0.5 at the finishing feed."""
    data = _plain_sleeve()
    data["features"].insert(4, feat("fillet", radius=2.0, tol_plus=0.2, tol_minus=-0.2))
    res = gen(data)
    assert res.text is not None, res.problems
    assert (
        "G1X29.975Z-1.0F0.1\nG1Z-13.0F0.15\nG2X33.975Z-15.0R2.0F0.1\nG1X43.975F0.15\n"
        "G3X44.975Z-15.5R0.5F0.1\n" in res.text
    )
    geo, _ = read_geometry(data)
    assert geo is not None and geo.od[0].fillet == 2.0
    v = validate(res.text, MachineContext({t.tool_code for t in TOOLS}, None, 3000))
    assert v.errors == []


def test_a_fillet_in_a_bore_turns_the_other_way() -> None:
    """R1 at the bottom of the Ø26 bore, down onto the Ø22 step: G3 inside."""
    data = _plain_sleeve()
    data["features"].insert(8, feat("fillet", radius=1.0))
    res = gen(data)
    assert res.text is not None, res.problems
    assert "G1Z-9.0F0.12\nG3X24.025Z-10.0R1.0F0.08\nG1X22.025F0.12\n" in res.text


def test_fillet_checks() -> None:
    data = _plain_sleeve()
    data["features"].insert(4, feat("fillet", radius=8.0))  # 29.975 + 16 > the 43.975 start
    assert any("taller than the shoulder" in p for p in gen(data).problems)
    data = _plain_sleeve()
    data["features"].insert(4, feat("fillet", radius=14.5))  # longer than the 15 long step
    assert any("longer than the step" in p for p in gen(data).problems)
    data = _plain_sleeve()
    data["features"].insert(3, feat("fillet", radius=1.0))  # after a chamfer, not a step
    assert any("must come right after the OD or bore" in p for p in gen(data).problems)
    data = _plain_sleeve()
    data["features"].insert(4, feat("fillet", radius=0.2))  # smaller than the R0.4 nose
    res = gen(data)
    assert res.text is not None, res.problems
    assert any("Fillet R0.2" in n and "leaves R0.4" in n for n in res.notes), res.notes


def test_3227c07701_fillet_and_face_groove_follow_the_drawing(
    client: TestClient, settings: Settings, db: Session, make_user: UserFactory
) -> None:
    """Drawing 3227C07701: R3 into the Ø31 shoulder (as O0003: G02 X28.22 Z-34 R3) and the
    Detail B face groove in the flange, finished to Z-2.855 (O0003: Z-2.85)."""
    from app.seed import run_seed

    run_seed(settings, db)
    m = db.scalar(select(Machine).where(Machine.key == "lmw-smarturn-55-04927"))
    assert m is not None
    _, r = _plan_and_preview(client, db, headers_for(make_user(Role.PROGRAMMER)), "3227C07701", m)
    assert r["ok"], r["problems"]
    first, second = r["text"].split("(2ND OPN - PART TURNED AROUND, Z0 = FINISHED BACK FACE)")
    assert "G1Z-31.0F0.15\nG2X28.22Z-34.0R3.0F0.1\nG1X29.9F0.15\nG1X30.9Z-34.5F0.1\n" in first
    assert "G1Z-2.855F" in second and "T0808" in second


def test_1816c01001_flange_edge_gets_its_chamfer(
    client: TestClient, settings: Settings, db: Session, make_user: UserFactory
) -> None:
    """Drawing 1816C01001: 45 deg x 0.25 on the Ø31 flange edge, cut by the finishing tool in one
    pass after turning the part around."""
    from app.seed import run_seed

    run_seed(settings, db)
    m = db.scalar(select(Machine).where(Machine.key == "lmw-smarturn-55-04927"))
    assert m is not None
    _, r = _plan_and_preview(client, db, headers_for(make_user(Role.PROGRAMMER)), "1816C01001", m)
    assert r["ok"], r["problems"]
    second = r["text"].split("(2ND OPN - PART TURNED AROUND, Z0 = FINISHED BACK FACE)")[1]
    assert "N500G0X30.4\nG1Z0.0F0.15\nG1X30.9Z-0.25F0.1\nG1Z-7.1F0.15\n" in second


def test_the_operator_is_told_to_turn_the_part_around() -> None:
    """Second clamping: the machine stops (M00) with the spindle and coolant off and the turret
    home, and the comments at the stop tell the operator what to do. The back end's first block
    can still be found by sequence search."""
    res = gen(boss_suction_pipe(), face_groove_setup(), tools=[*TOOLS, FACE_GROOVE_TOOL])
    assert res.text is not None, res.problems
    first, second = res.text.split("(2ND OPN - PART TURNED AROUND, Z0 = FINISHED BACK FACE)")
    stop = first.rstrip().splitlines()[-8:]
    assert stop[:2] == ["M09", "G28U0W0M05"]
    assert stop[2] == "(OPERATOR - TURN THE PART AROUND)"
    assert stop[-1] == "M00(TURN PART AROUND)"
    assert "(3. TOUCH OFF THE BACK FACE AS Z" in "\n".join(stop)
    assert "M30" not in first  # one program: the second side runs on Cycle Start
    assert res.text.count("M30") == 1 and res.text.rstrip().endswith("M30\n%")
    n = re.search(r"SEARCH N(\d+)\)", first)
    assert n and second.lstrip().startswith(f"N{n.group(1)}(")
    turn = [o for o in res.operations if o["key"] == "turn"]
    assert len(turn) == 1 and "M00" in turn[0]["summary"]
    # the turn-around stop re-clamps the part: the tool path starts a new operation there
    plot = backplot(res.text)
    assert len({s.op for s in plot.segments}) == 2


def test_each_operation_has_its_program_lines() -> None:
    """Step by step: every operation lists exactly the lines that make it, in order and without
    gaps, from the first tool to the end of the last operation."""
    res = gen(boss_suction_pipe(), face_groove_setup(), tools=[*TOOLS, FACE_GROOVE_TOOL])
    assert res.text is not None, res.problems
    lines = res.text.splitlines()
    ops = res.operations
    assert lines[ops[0]["first_line"] - 1].startswith("N1(")
    for a, b in zip(ops, ops[1:], strict=False):
        assert b["first_line"] == a["last_line"] + 1
    for o in ops:
        body = lines[o["first_line"] - 1 : o["last_line"]]
        if o["key"] == "turn":
            assert body[0] == "(OPERATOR - TURN THE PART AROUND)"
            assert "M00(TURN PART AROUND)" in body
            continue
        # one tool block: from its N block to just before the next one, with nothing else in it
        assert re.fullmatch(r"N\d+\(.*\)", body[0]) and o["tool_code"] in body, o
        assert not any(re.match(r"N\d+\(", ln) for ln in body[1:]), o
        text = "\n".join(body)
        # a profile N..-N.. named in the summary is roughed (G71) / finished (G70) in this step
        prof = re.search(r"N(\d+)-N(\d+)", o["summary"])
        if prof and o["key"] in ("rough", "finish", "bore"):
            assert f"P{prof[1]}Q{prof[2]}" in text, o
        if o["key"] == "finish":
            assert "G71" not in text
    assert lines[ops[-1]["last_line"] :] == ["M30", "%"]  # the last tool ends with M09, M05


def test_the_clamped_side_is_never_cut() -> None:
    """No tool working on the outside ever goes into what the chuck holds: after turning the
    part around, the grip length on the finished front end (no face cut, no turning there); in
    the first clamping, the bar behind the part-off blade."""
    s = face_groove_setup()
    res = gen(boss_suction_pipe(), s, tools=[*TOOLS, FACE_GROOVE_TOOL])
    assert res.text is not None, res.problems
    length, back_stock = 67.0, 0.5  # the test part's overall length, the back-face stock
    # drills and boring bars work inside the hole
    inside = {int(s[k]["tool_code"][1:3]) for k in ("drill", "bore") if k in s}
    for seg in backplot(res.text).segments:
        if seg.tool is None or seg.tool in inside:
            continue
        z = min(p[0] for p in seg.points)
        if seg.op == 2:
            assert z >= -(length - 10.0) - 1e-6, (seg.line, z)  # 10 mm grip on the front end
        else:
            assert z >= -(length + back_stock) - 3.0 - 1e-6, (seg.line, z)  # behind the blade
    # the bar sticks out far enough for the blade to clear the jaws: 1 + 67 + 0.5 + 3 + 2
    assert "(BAR OUT OF THE JAWS AT LEAST 73.5 MM)" in res.text


def test_a_cut_into_the_clamped_side_is_refused() -> None:
    """With the jaws holding 66 of the 67 mm, the face groove in the back face (2.855 deep) would
    cut the clamped side: no program, and the problem says which line and why."""
    s = face_groove_setup()
    s["general"] = {**s["general"], "grip": 66.0}
    res = gen(boss_suction_pipe(), s, tools=[*TOOLS, FACE_GROOVE_TOOL])
    assert res.text is None
    assert res.problems and all("never cut" in p for p in res.problems)
    assert "after turning the part around" in res.problems[0]


def stud(order: str) -> dict[str, Any]:
    """2330C12501 STUD-SPECIAL (A = Ø25±0.5, B = 36, C = 18), rows in the order given."""
    rows = {
        "chamfer": feat("chamfer", size=1.0, angle=45.0),
        "od12": feat("od", diameter=12.0, length=22.0, tol_plus=0.0, tol_minus=-0.27),
        "thread": feat("thread", size="M12", pitch=1.5, length=18.0, tol_class="6g"),
        "fillet": feat("fillet", radius=2.0),
        "od35": feat("od", diameter=35.0, length=14.0, tol_plus=0.8, tol_minus=-0.8),
        "flip": feat("flip"),
        "bore": feat("bore", diameter=25.0, depth=10.0, tol_plus=0.5, tol_minus=-0.5),
    }
    return {
        "header": {
            "material_grade": cell("EN8"),
            "bar_diameter": cell(40.0),
            "overall_length": cell(36.0),
        },
        "features": [rows[k] for k in order.split()],
    }


def test_rows_in_any_order_are_arranged_for_the_program() -> None:
    """The AI listed the thread between the Ø12 step and its R1 fillet: the rows are put in the
    order the program needs, so the program is made, and it is the same as from the right order."""
    from app.services.feature_tables import arrange_features, normalise

    ai_order = stud("chamfer od12 thread fillet od35 flip bore")
    right = stud("chamfer od12 fillet thread od35 flip bore")
    assert [f["type"] for f in arrange_features(ai_order["features"])] == [
        "chamfer",
        "od",
        "fillet",
        "thread",
        "od",
        "flip",
        "bore",
    ]
    # a corner separated from its step by a thread is moved back onto the step
    odd = stud("thread chamfer od12 fillet od35 flip bore")
    assert [f["type"] for f in arrange_features(odd["features"])] == [
        "thread",
        "chamfer",
        "od",
        "fillet",
        "od",
        "flip",
        "bore",
    ]
    # saving the table stores the arranged order
    assert [f["type"] for f in normalise(ai_order)["features"]][:4] == [
        "chamfer",
        "od",
        "fillet",
        "thread",
    ]
    s = setup()
    s["back"] = {"face_stock": 0.5}
    a = gen(ai_order, s)
    b = gen(right, s)
    assert a.text is not None, a.problems
    assert not any("fillet must come" in x for x in a.problems)
    assert a.text == b.text


def test_stud_back_recess_is_drilled_from_the_back_never_through_the_thread() -> None:
    """2330C12501: the Ø25 x 10 recess is in the back face of the Ø35 flange. Drilling it from
    the front would run a Ø20 drill through the Ø12 threaded end (operators: scrap part). It is
    drilled from the back, flat to the recess floor; the front is faced and parted to centre."""
    s = setup()
    s["back"] = {"face_stock": 0.5}
    r = gen(stud("chamfer od12 fillet thread od35 flip bore"), s)
    assert r.problems == [] and r.text
    first, second = r.text.split("M00(TURN PART AROUND)")
    assert "G74" not in first and "T0101" not in first  # no drill on the threaded side
    assert "G1X-1.6F0.2" in first  # front faced to centre
    assert "X0.0F0.025" in first  # parted right off
    assert "T0101" in second and "G74Z-10.0" in second  # drilled from the back, 10 deep
    # no relief groove: the thread runs out over 0.8 lead, clear of the R2 fillet from Z-20
    assert "G76P010860Q50R0.05\nG76X10.059Z-19.2P920Q300F1.5" in first
    assert "USE A SPLIT THREADED" in first  # 2nd op grips the M12 thread


def test_a_hole_that_breaks_through_the_outside_is_refused() -> None:
    geo, problems = read_geometry(
        _side_table(
            {"type": "od", "diameter": 12.0, "length": 20.0},
            {"type": "drill", "diameter": 14.0, "depth": 10.0},
        )
    )
    assert geo is None
    assert any("would break through the D12.0 outside" in q for q in problems)
