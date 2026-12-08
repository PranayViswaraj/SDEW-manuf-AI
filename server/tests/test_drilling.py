"""FANUC 0i-MF drilling programs (docs/fanuc-0i-mf-reference.md)."""

from typing import Any

from fastapi.testclient import TestClient

from app.db.models import Role
from app.gcode.drilling import fmt, generate
from tests.conftest import UserFactory, headers_for


def plate(*holes: dict[str, Any], **kw: Any) -> dict[str, Any]:
    return {
        "part_number": "TEST-PLATE",
        "title": "PLATE",
        "stock": {"x": 100.0, "y": 60.0, "z": 20.0},
        "origin": kw.get("origin", "corner"),
        "holes": list(holes),
        "settings": kw.get("settings", {}),
    }


def test_values_always_have_a_decimal_point() -> None:
    assert fmt(10) == "10.0" and fmt(-2.5) == "-2.5" and fmt(0) == "0.0" and fmt(-0.0001) == "0.0"


def test_safe_start_tool_change_and_end_follow_the_0i_mf_rules() -> None:
    r = generate(plate({"x": 20, "y": 20, "kind": "drill", "size": 8, "through": True}))
    assert r.problems == [] and r.text
    lines = r.text.splitlines()
    assert lines[0] == "%" and lines[-1] == "%" and lines[-2] == "M30"
    assert lines[-4] == "G91G28Y0."
    assert "G21G17G40G49G80G90G94" in lines and lines.index("G91G28Z0.") < lines.index("T01M06")
    assert "G28Z0." not in [ln for ln in lines if not ln.startswith("G91")]  # never G28 in G90
    # each tool: change, work offset + spindle on, length offset on a Z move, then the cycle
    i = lines.index("T02M06")
    assert lines[i + 1] == "G54G00X20.0Y20.0S990M03"
    assert lines[i + 2] == "G43Z50.0H02M08"
    # D8 through 20: 20 + point 2.4 + 1 = 23.4, G81 (shallower than 3D + point = 26.4)
    assert lines[i + 3] == "G98G81X20.0Y20.0Z-23.4R2.0F143.0"
    assert lines[i + 4] == "G80"


def test_spot_every_hole_then_drill_g99_between_holes_g98_on_the_last() -> None:
    r = generate(
        plate(
            {"x": 10, "y": 10, "kind": "drill", "size": 6, "depth": 10},
            {"x": 50, "y": 10, "kind": "drill", "size": 6, "depth": 10},
            {"x": 90, "y": 10, "kind": "drill", "size": 6, "depth": 10},
        )
    )
    assert r.text
    spot = [ln for ln in r.text.splitlines() if "G82" in ln]
    assert len(spot) == 3 and spot[0].startswith("G99") and spot[-1].startswith("G98")
    assert all("P200" in ln for ln in spot)  # dwell given in every block that uses it
    drills = [ln for ln in r.text.splitlines() if "G81" in ln or "G83" in ln]
    assert [ln[:3] for ln in drills] == ["G99", "G99", "G98"]
    # nearest-neighbour route: the spot drill goes 10, 50, 90; the drill starts where it ended
    assert [ln.split("X")[1].split("Y")[0] for ln in spot] == ["10.0", "50.0", "90.0"]
    assert [ln.split("X")[1].split("Y")[0] for ln in drills] == ["90.0", "50.0", "10.0"]


def test_deep_hole_pecks_with_q_of_one_diameter() -> None:
    r = generate(plate({"x": 50, "y": 30, "kind": "drill", "size": 5, "through": True}))
    assert r.text
    assert "G98G83X50.0Y30.0Z-22.5R2.0Q5.0F" in r.text  # 20 + 1.5 + 1, depth > 3D


def test_rigid_tap_m29_then_g84_with_feed_pitch_times_speed() -> None:
    r = generate(plate({"x": 30, "y": 30, "kind": "tap", "size": "M8", "depth": 12}))
    assert r.problems == [] and r.text
    lines = r.text.splitlines()
    # tap drill 8 - 1.25 = 6.75 to thread 12 + 3P + point
    assert any(ln.startswith("G98G81X30.0Y30.0Z-17.77") for ln in lines)
    k = next(i for i, ln in enumerate(lines) if "G84" in ln)
    s = int(lines[k - 1].removeprefix("M29S"))
    assert lines[k - 1].startswith("M29S")  # nothing between M29 S and G84 (PS0203)
    f = float(lines[k].split("F")[1])
    assert abs(f - 1.25 * s) < 1e-6
    assert "Z-12.0R2.0P300" in lines[k] and lines[k + 1] == "G80"


def test_reamed_hole_is_drilled_under_size_then_reamed_g85() -> None:
    r = generate(plate({"x": 30, "y": 30, "kind": "ream", "size": 10, "through": True}))
    assert r.text and "D9.7 DRILL" in r.text and "D10.0 H7 REAMER" in r.text
    assert "G98G85X30.0Y30.0Z-21.0R2.0F" in r.text


def test_holes_off_the_stock_or_too_close_are_refused() -> None:
    r = generate(
        plate(
            {"x": 2, "y": 30, "kind": "drill", "size": 8, "through": True},
            {"x": 50, "y": 30, "kind": "drill", "size": 10, "through": True},
            {"x": 58, "y": 30, "kind": "drill", "size": 10, "through": True},
        )
    )
    assert r.text is None
    assert any("Hole 1" in q and "off the stock" in q for q in r.problems)
    assert any("Holes 2 and 3 overlap" in q for q in r.problems)


def test_centre_origin_puts_x0_y0_in_the_middle() -> None:
    r = generate(plate({"x": -40, "y": 0, "kind": "drill", "size": 6, "depth": 5}, origin="centre"))
    assert r.problems == [] and r.text and "X0 Y0 = CENTRE OF THE STOCK" in r.text


def test_clamps_on_top_return_to_the_initial_level_every_hole() -> None:
    r = generate(
        plate(
            {"x": 10, "y": 10, "kind": "drill", "size": 6, "depth": 5},
            {"x": 30, "y": 10, "kind": "drill", "size": 6, "depth": 5},
            settings={"clamps_on_top": True, "spot": False},
        )
    )
    assert r.text and "G99" not in r.text


def test_simulator_moves_one_per_hole_and_tool() -> None:
    r = generate(plate({"x": 30, "y": 30, "kind": "tap", "size": "M10", "through": True}))
    kinds = [m["kind"] for m in r.moves]
    assert kinds == ["spot", "drill", "tap"]
    assert all(m["t0"] < m["t1"] <= m["t2"] for m in r.moves)


def test_api_returns_the_program(client: TestClient, make_user: UserFactory) -> None:
    h = headers_for(make_user(Role.PROGRAMMER))
    res = client.post(
        "/api/milling/drill",
        json=plate({"x": 30, "y": 30, "kind": "drill", "size": 8, "through": True}),
        headers=h,
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["problems"] == [] and body["text"].startswith("%\nO2001(TEST-PLATE PLATE)")
