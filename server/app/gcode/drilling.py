"""Drilling programs for a FANUC 0i-MF vertical machining centre.

Rules from the FANUC 0i-F machining-centre operator's manual (B-64604EN-2), written up in
docs/fanuc-0i-mf-reference.md:

- safe line G21 G17 G40 G49 G80 G90 G94, Z home with G91 G28 Z0. (never G28 in G90);
- per tool: T M06, G54 G00 X Y S M03, G43 Z H M08 (length offset on a Z move, before cutting);
- canned cycles: G81 drill (depth up to 3 x D), G83 peck (deeper, Q = one diameter), G82 spot
  with dwell, G85 ream (feed in and out), rigid tap M29 S then G84 with F = pitch x S (G94);
- G99 (back to R) between holes, G98 (back to the initial level) on the last hole of a tool;
  every value written with a decimal point; Q and P given in every cycle block that uses them;
- G80 before any G00/G01, M09 M05, G91 G28 Z0. at the end of each tool, M30.

The machine's own details are not known yet (spindle limit, tool numbers, rigid tap M code,
clamps on top of the part): each one is a setting with a safe default, listed in the program
header and in the notes, to be checked on the machine.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

# ISO 261 coarse pitches; the tap drill is D - P (ISO 2306, about 77% thread)
COARSE_PITCH = {
    3: 0.5,
    4: 0.7,
    5: 0.8,
    6: 1.0,
    8: 1.25,
    10: 1.5,
    12: 1.75,
    14: 2.0,
    16: 2.0,
    18: 2.5,
    20: 2.5,
    22: 2.5,
    24: 3.0,
}

# cutting speed (m/min) for HSS-Co drills / taps / reamers, and drill feed (mm/rev per mm of
# diameter, with limits): conservative starting values for an untested machine
MATERIALS: dict[str, dict[str, float]] = {  # noqa: E501 (one material per line)
    "steel": {"vc_drill": 25.0, "vc_tap": 8.0, "vc_ream": 8.0, "f_per_d": 0.018, "f_max": 0.30},
    "stainless": {"vc_drill": 12.0, "vc_tap": 4.0, "vc_ream": 5.0, "f_per_d": 0.012, "f_max": 0.2},
    "cast_iron": {"vc_drill": 22.0, "vc_tap": 8.0, "vc_ream": 8.0, "f_per_d": 0.022, "f_max": 0.35},
    "aluminium": {
        "vc_drill": 60.0,
        "vc_tap": 15.0,
        "vc_ream": 15.0,
        "f_per_d": 0.022,
        "f_max": 0.4,
    },
    "brass": {"vc_drill": 45.0, "vc_tap": 12.0, "vc_ream": 12.0, "f_per_d": 0.02, "f_max": 0.35},
}

SPOT_DIA = 10.0  # 90 deg spot drill
POINT = 0.3  # 118 deg drill point length as a fraction of the diameter
MIN_EDGE = 1.0  # mm of material between a hole and the edge of the stock
MIN_WEB = 1.0  # mm between two holes


def fmt(v: float) -> str:
    """FANUC value: always with a decimal point (X10 would be 0.010 mm on IS-B)."""
    s = f"{v:.3f}".rstrip("0")
    if s.endswith("."):
        s += "0"
    return "0.0" if s in ("-0.0", "-0.") else s


@dataclass
class Hole:
    n: int  # row number in the table (1-based)
    x: float
    y: float
    kind: str  # drill | tap | ream
    dia: float  # finished diameter (tap: nominal size)
    depth: float | None  # full-diameter (drill/ream) or thread (tap) depth; None = through
    pitch: float | None = None
    label: str = ""


@dataclass
class Tool:
    t: int
    kind: str  # spot | drill | tap | ream
    dia: float
    name: str
    rpm: int = 0
    feed: float = 0.0  # mm/min
    pitch: float | None = None


@dataclass
class Settings:
    material: str = "steel"
    spindle_max: int = 6000
    feed_max: float = 2000.0
    initial_z: float = 50.0  # initial level (above clamps)
    r_clear: float = 2.0  # R level above the top face
    clamps_on_top: bool = False  # True: back to the initial level between every hole
    rigid_tap_m: str = "M29"
    first_tool: int = 1
    coolant: bool = True
    spot: bool = True


@dataclass
class Result:
    text: str | None
    problems: list[str]
    notes: list[str] = field(default_factory=list)
    operations: list[dict[str, Any]] = field(default_factory=list)
    moves: list[dict[str, Any]] = field(default_factory=list)  # for the simulator


def _num(v: Any) -> float | None:
    if v is None or v == "":
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def parse_holes(rows: list[dict[str, Any]], p: list[str]) -> list[Hole]:
    holes: list[Hole] = []
    for i, r in enumerate(rows, start=1):
        name = f"Hole {i}"
        kind = str(r.get("kind") or "drill").lower()
        if kind not in ("drill", "tap", "ream"):
            p.append(f"{name}: type must be drill, tap or ream.")
            continue
        x, y = _num(r.get("x")), _num(r.get("y"))
        if x is None or y is None:
            p.append(f"{name}: enter the X and Y position.")
            continue
        through = bool(r.get("through"))
        depth = None if through else _num(r.get("depth"))
        if not through and (depth is None or depth <= 0):
            p.append(f"{name}: enter a depth above 0, or tick 'through'.")
            continue
        pitch: float | None = None
        size = str(r.get("size") or "").strip().upper().replace(" ", "")
        if kind == "tap":
            m = re.fullmatch(r"M(\d+(?:\.\d+)?)(?:X(\d+(?:\.\d+)?))?", size)
            if not m:
                p.append(f"{name}: tap size like M8 or M10x1.25.")
                continue
            dia = float(m.group(1))
            pitch = float(m.group(2)) if m.group(2) else COARSE_PITCH.get(int(dia))
            if pitch is None or dia != int(dia) and not m.group(2):
                p.append(
                    f"{name}: no standard coarse pitch for M{fmt(dia)}: give it (M{fmt(dia)}x1.5)."
                )
                continue
            label = f"M{fmt(dia).removesuffix('.0')}x{fmt(pitch).removesuffix('.0')}"
        else:
            d = _num(r.get("size") if r.get("dia") is None else r.get("dia"))
            if d is None or d <= 0:
                p.append(f"{name}: enter the hole diameter.")
                continue
            dia = d
            label = f"D{fmt(dia)}" + (" H7" if kind == "ream" else "")
        holes.append(Hole(i, x, y, kind, dia, depth, pitch, label))
    return holes


def _check(holes: list[Hole], stock: tuple[float, float, float], origin: str, p: list[str]) -> None:
    sx, sy, sz = stock
    x0, y0 = (-sx / 2, -sy / 2) if origin == "centre" else (0.0, 0.0)
    for h in holes:
        r = h.dia / 2
        edge = min(h.x - r - x0, x0 + sx - h.x - r, h.y - r - y0, y0 + sy - h.y - r)
        if edge < MIN_EDGE - 1e-9:
            p.append(
                f"Hole {h.n} (D{fmt(h.dia)} at X{fmt(h.x)} Y{fmt(h.y)}) is "
                + ("off the stock" if edge < 0 else f"only {fmt(edge)} mm from the edge")
                + f" (at least {fmt(MIN_EDGE)} needed). Check the position and the origin."
            )
        if h.depth is not None and h.depth > sz + 1e-9:
            p.append(
                f"Hole {h.n}: depth {fmt(h.depth)} is more than the stock thickness {fmt(sz)}; "
                "tick 'through'."
            )
        if h.dia > 32:
            p.append(
                f"Hole {h.n}: D{fmt(h.dia)} is above 32 mm; it is a boring or helical milling "
                "job, not a drill."
            )
        if h.kind == "ream" and h.dia < 3:
            p.append(f"Hole {h.n}: reamed holes below 3 mm are not supported.")
    for i, a in enumerate(holes):
        for b in holes[i + 1 :]:
            gap = math.hypot(a.x - b.x, a.y - b.y) - (a.dia + b.dia) / 2
            if gap < MIN_WEB - 1e-9:
                p.append(
                    f"Holes {a.n} and {b.n} overlap or are too close (wall {fmt(max(gap, 0))} mm, "
                    f"at least {fmt(MIN_WEB)} needed)."
                )


def _rpm(vc: float, d: float, s: Settings) -> int:
    return max(100, min(s.spindle_max, int(round(1000 * vc / (math.pi * d) / 10) * 10)))


def _drill_size(h: Hole) -> float:
    """The drill for this hole: tap drill D - P, reamer allowance, or the hole size."""
    if h.kind == "tap":
        assert h.pitch is not None
        return round(h.dia - h.pitch, 2)
    if h.kind == "ream":
        return round(h.dia - (0.2 if h.dia <= 6 else 0.3 if h.dia <= 20 else 0.5), 1)
    return h.dia


def _order(pts: list[Hole], start: tuple[float, float]) -> list[Hole]:
    """Nearest-neighbour route from start: short rapid moves between holes."""
    left = list(pts)
    out: list[Hole] = []
    cx, cy = start
    while left:
        nxt = min(left, key=lambda h: (math.hypot(h.x - cx, h.y - cy), h.n))
        out.append(nxt)
        left.remove(nxt)
        cx, cy = nxt.x, nxt.y
    return out


def generate(data: dict[str, Any]) -> Result:
    p: list[str] = []
    notes: list[str] = []
    st = data.get("stock") or {}
    sx, sy, sz = _num(st.get("x")), _num(st.get("y")), _num(st.get("z"))
    if not sx or not sy or not sz or sx <= 0 or sy <= 0 or sz <= 0:
        p.append("Stock size: enter X, Y and thickness above 0.")
        sx, sy, sz = 1.0, 1.0, 1.0
    origin = "centre" if data.get("origin") == "centre" else "corner"
    s = Settings()
    for k, v in (data.get("settings") or {}).items():
        if hasattr(s, k) and v is not None:
            setattr(s, k, type(getattr(s, k))(v))
    if s.material not in MATERIALS:
        p.append(f"Material: one of {', '.join(MATERIALS)}.")
        s.material = "steel"
    if s.initial_z < s.r_clear + 5 or s.r_clear <= 0:
        p.append("Initial level must be at least 5 mm above the R level, and R above the top face.")
    holes = parse_holes(list(data.get("holes") or []), p)
    if not holes and not p:
        p.append("Enter at least one hole.")
    _check(holes, (sx, sy, sz), origin, p)
    if p:
        return Result(None, p)

    mat = MATERIALS[s.material]
    # ---- tools: spot drill, drills by size, then reamers, then taps
    tools: list[Tool] = []
    t_no = s.first_tool

    def add(kind: str, dia: float, name: str, pitch: float | None = None) -> Tool:
        nonlocal t_no
        for t in tools:
            if t.kind == kind and abs(t.dia - dia) < 1e-6 and t.pitch == pitch:
                return t
        t = Tool(t_no, kind, dia, name, pitch=pitch)
        t_no += 1
        tools.append(t)
        return t

    jobs: list[tuple[Tool, list[Hole]]] = []
    if s.spot:
        spot = add("spot", SPOT_DIA, f"D{fmt(SPOT_DIA)} 90DEG SPOT DRILL")
        jobs.append((spot, holes))
    by_drill: dict[float, list[Hole]] = {}
    for h in holes:
        by_drill.setdefault(_drill_size(h), []).append(h)
    for d in sorted(by_drill):
        jobs.append((add("drill", d, f"D{fmt(d)} DRILL"), by_drill[d]))
    for h in sorted((h for h in holes if h.kind == "ream"), key=lambda h: h.dia):
        jobs.append((add("ream", h.dia, f"D{fmt(h.dia)} H7 REAMER"), [h]))
    for h in sorted((h for h in holes if h.kind == "tap"), key=lambda h: h.dia):
        jobs.append((add("tap", h.dia, f"{h.label} TAP", h.pitch), [h]))
    # merge consecutive jobs of the same tool (reamers / taps of one size)
    merged: list[tuple[Tool, list[Hole]]] = []
    for t, hs in jobs:
        if merged and merged[-1][0] is t:
            merged[-1][1].extend(hs)
        else:
            merged.append((t, list(hs)))

    for t in tools:
        if t.kind == "spot":
            t.rpm = _rpm(mat["vc_drill"], t.dia, s)
            t.feed = round(t.rpm * min(mat["f_max"], mat["f_per_d"] * 5), 0)
        elif t.kind == "drill":
            t.rpm = _rpm(mat["vc_drill"], t.dia, s)
            f_rev = max(0.03, min(mat["f_max"], mat["f_per_d"] * t.dia))
            t.feed = round(t.rpm * f_rev, 0)
        elif t.kind == "ream":
            t.rpm = _rpm(mat["vc_ream"], t.dia, s)
            t.feed = round(t.rpm * max(0.05, min(0.6, 2 * mat["f_per_d"] * t.dia)), 0)
        else:  # rigid tap: F = pitch x S exactly
            t.rpm = min(_rpm(mat["vc_tap"], t.dia, s), 1500)
            assert t.pitch is not None
            t.feed = round(t.pitch * t.rpm, 3)
        if t.feed > s.feed_max:
            if t.kind == "tap":
                t.rpm = int(s.feed_max / (t.pitch or 1) // 10 * 10)
                t.feed = round((t.pitch or 0) * t.rpm, 3)
            else:
                t.feed = s.feed_max

    # ---- depths (Z0 = top face; Z negative into the part)
    def depths(t: Tool, h: Hole) -> tuple[float, str]:
        """Z of the tool tip at the bottom, and what that means."""
        if t.kind == "spot":
            # 90 deg spot: a chamfer 0.4 mm over the drill size (diameter = 2 x depth)
            d = (
                min(_drill_size(h) + 0.4, SPOT_DIA - 0.5)
                if h.kind != "tap"
                else min(h.dia + 0.4, SPOT_DIA - 0.5)
            )
            return -round(d / 2, 2), f"spot D{fmt(round(d, 1))}"
        if t.kind == "drill":
            pt = round(POINT * t.dia, 2)
            if h.depth is None:
                return -round(sz + pt + 1.0, 2), f"through: {fmt(sz)} + point {fmt(pt)} + 1.0"
            if h.kind == "tap":
                assert h.pitch is not None
                full = h.depth + 3 * h.pitch  # room below the thread for the tap's lead
                if full > sz - 0.5:
                    return -round(sz + pt + 1.0, 2), "tap drill through (no room below the thread)"
                return -round(full + pt, 2), f"thread {fmt(h.depth)} + 3P + point"
            if h.kind == "ream" and h.depth + 1.0 + pt <= sz:
                return -round(h.depth + 1.0 + pt, 2), f"ream depth {fmt(h.depth)} + 1.0 + point"
            return -round(h.depth + pt, 2), f"full diameter to {fmt(h.depth)} + point {fmt(pt)}"
        if t.kind == "ream":
            if h.depth is None:
                return -round(sz + 1.0, 2), "through + 1.0"
            return -round(h.depth, 2), f"depth {fmt(h.depth)}"
        # tap
        if h.depth is None:
            assert h.pitch is not None
            return -round(sz + 2 * h.pitch, 2), "through + 2P"
        return -round(h.depth, 2), f"thread depth {fmt(h.depth)}"

    for t, hs in merged:
        if t.kind == "tap":
            for h in hs:
                if h.depth is not None and h.pitch is not None and h.depth + 3 * h.pitch > sz - 0.5:
                    notes.append(
                        f"Hole {h.n} {h.label}: blind thread {fmt(h.depth)} deep in {fmt(sz)} "
                        "stock leaves no room for the tap lead: the tap drill goes through."
                    )

    # ---- program
    pn = str(data.get("part_number") or "PART").upper()[:20]
    title = str(data.get("title") or "DRILLING").upper()[:20]
    onum = int(_num(data.get("program_number")) or 2001)
    prog: list[str] = ["%", f"O{onum:04d}({_c(pn)} {_c(title)})"]
    prog.append("(GENERATED FOR FANUC 0I-MF - CHECK ON THE MACHINE BEFORE RUNNING)")
    prog.append(f"(MATERIAL {_c(s.material)} STOCK X{fmt(sx)} Y{fmt(sy)} Z{fmt(sz)})")
    if origin == "centre":
        prog.append("(G54: X0 Y0 = CENTRE OF THE STOCK, Z0 = TOP FACE)")
    else:
        prog.append("(G54: X0 Y0 = FRONT LEFT CORNER OF THE STOCK, Z0 = TOP FACE)")
    if any(h.depth is None for h in holes):
        prog.append("(THROUGH HOLES: SET THE PART ON PARALLELS CLEAR OF THE HOLES)")
    for t in tools:
        extra = f" P{fmt(t.pitch)}" if t.pitch else ""
        prog.append(f"(T{t.t:02d} {_c(t.name)}{extra} S{t.rpm} F{fmt(t.feed)})")
    prog.append("G21G17G40G49G80G90G94")
    prog.append("G91G28Z0.")
    prog.append("G90")
    ops: list[dict[str, Any]] = []
    moves: list[dict[str, Any]] = []
    clock = 0.0
    pos = (0.0, 0.0)
    n = 0
    for t, hs in merged:
        n += 1
        route = _order(hs, pos)
        prog.append(f"N{n}(T{t.t:02d} {_c(t.name)})")
        prog.append(f"T{t.t:02d}M06")
        first = route[0]
        prog.append(f"G54G00X{fmt(first.x)}Y{fmt(first.y)}S{t.rpm}M03")
        prog.append(f"G43Z{fmt(s.initial_z)}H{t.t:02d}" + ("M08" if s.coolant else ""))
        r = s.r_clear
        z_list: list[float] = []
        for k, h in enumerate(route):
            z, _why = depths(t, h)
            z_list.append(z)
            last = k == len(route) - 1
            ret = "G98" if (last or s.clamps_on_top) else "G99"
            if t.kind == "tap":
                # rigid tap: M29 S just before the cycle, nothing between (PS0203), S again
                # after G80 (it clears S to 0)
                prog.append(f"{s.rigid_tap_m}S{t.rpm}")
                prog.append(f"{ret}G84X{fmt(h.x)}Y{fmt(h.y)}Z{fmt(z)}R{fmt(r)}P300F{fmt(t.feed)}")
                prog.append("G80")
                continue
            if t.kind == "spot":
                cyc = f"G82X{fmt(h.x)}Y{fmt(h.y)}Z{fmt(z)}R{fmt(r)}P200F{fmt(t.feed)}"
            elif t.kind == "ream":
                cyc = f"G85X{fmt(h.x)}Y{fmt(h.y)}Z{fmt(z)}R{fmt(r)}F{fmt(t.feed)}"
            else:
                deep = -z > 3 * t.dia + POINT * t.dia
                q = max(1.0, round(t.dia, 1))
                cyc = (
                    f"G83X{fmt(h.x)}Y{fmt(h.y)}Z{fmt(z)}R{fmt(r)}Q{fmt(q)}F{fmt(t.feed)}"
                    if deep
                    else f"G81X{fmt(h.x)}Y{fmt(h.y)}Z{fmt(z)}R{fmt(r)}F{fmt(t.feed)}"
                )
            # every hole a full cycle block: plain to read and to restart from
            prog.append(f"{ret}{cyc}")
        if t.kind != "tap":
            prog.append("G80")
        prog.append(f"G00Z{fmt(s.initial_z)}" + ("M09" if s.coolant else ""))
        prog.append("M05")
        prog.append("G91G28Z0.")
        prog.append("G90")
        prog.append("M01")
        # simulator: time each hole (rapids at 20 m/min, feed as programmed)
        t_start = clock + 6.0  # tool change and approach
        clock = t_start
        for h, z in zip(route, z_list, strict=True):
            dx = math.hypot(h.x - pos[0], h.y - pos[1])
            clock += dx / (20000 / 60)
            down = (r - z) / (t.feed / 60)
            up = down if t.kind in ("tap", "ream") else (r - z) / (20000 / 60)
            moves.append(
                {
                    "tool": t.t,
                    "kind": t.kind,
                    "dia": t.dia,
                    "hole": h.n,
                    "x": h.x,
                    "y": h.y,
                    "r": r,
                    "z": z,
                    "t0": round(clock, 3),
                    "t1": round(clock + down, 3),
                    "t2": round(clock + down + up, 3),
                }
            )
            clock += down + up + 0.3
            pos = (h.x, h.y)
        ops.append(
            {
                "tool": f"T{t.t:02d}",
                "name": t.name,
                "rpm": t.rpm,
                "feed": t.feed,
                "holes": [h.n for h in route],
                "summary": _summary(t, route, [depths(t, h) for h in route]),
            }
        )
    prog[-1:] = []  # no M01 after the last tool
    prog.append("G91G28Y0.")  # table forward to unload, incremental: never through work Y0
    prog.append("G90")
    prog.append("M30")
    prog.append("%")

    notes.append(
        "Machine details not known yet, check before running: tool numbers T/H match the "
        f"magazine, spindle limit {s.spindle_max} rpm, rigid tapping with {s.rigid_tap_m}, "
        f"clearance: initial level Z{fmt(s.initial_z)}, R Z{fmt(s.r_clear)}"
        + (
            " (G98 every hole: clamps on top)."
            if s.clamps_on_top
            else " (G99 between holes: nothing on top of the part)."
        )
    )
    notes.append(
        f"Cutting data: conservative HSS-Co values for {s.material}; raise them for carbide tools."
    )
    return Result("\n".join(prog) + "\n", [], notes, ops, moves)


def _c(text: str) -> str:
    """Comment text the control accepts: upper case, no brackets."""
    return re.sub(r"[()]", "", text).upper()


def _summary(t: Tool, hs: list[Hole], zs: list[tuple[float, str]]) -> str:
    what = {"spot": "Spot", "drill": "Drill", "ream": "Ream", "tap": "Rigid tap"}[t.kind]
    deepest = min(z for z, _ in zs)
    cyc = (
        "G82"
        if t.kind == "spot"
        else "G85"
        if t.kind == "ream"
        else "M29 + G84"
        if t.kind == "tap"
        else ("G83 peck" if -deepest > 3 * t.dia + POINT * t.dia else "G81")
    )
    holes = ", ".join(str(h.n) for h in hs)
    return (
        f"{what} {len(hs)} hole(s) ({holes}) with {cyc}, to Z{fmt(deepest)} "
        f"at S{t.rpm} F{fmt(t.feed)}"
    )
