"""Program generator: feature table -> FANUC 0i-TF lathe program (fixed, deterministic code).

Safety rule 2: this is NOT AI. The same inputs always give the same program text. It only uses:
- the engineer's values from the feature table (taken from the drawing),
- the machine's tool list and limits (entered from the machine),
- the setup a programmer confirms on screen (tools, speeds, feeds, cycle values), which is
  pre-filled from the company's proven programs or from the last setup saved for that machine.
Nothing is guessed: any value missing stops generation and is reported as a problem.

Every generated program is stored as a DRAFT, validated, back-plotted and must be approved by a
programmer before it can be sent (safety rule 3).

How the table is read (shown on screen as well):
- Z0 is the finished front face, X is a diameter. One clamping, machined from the front.
- OD features are listed from the front face; each length is that step's own length. Diameters
  must grow towards the chuck.
- Bores are listed from the front, largest first; each depth is measured from the front face.
- A chamfer or radius applies to the front corner of the OD or bore listed right after it.
  Chamfer: size = length along the axis, angle measured from the axis.
- Groove: diameter = groove bottom, position = front face to the groove's front wall.
- Bore groove: the same in the bore wall (diameter bigger than the bore), cut with an internal
  grooving bar that goes in 0.5 mm a side inside the smallest hole on its way.
- Thread: metric (M..) on the OD step with the same diameter, from that step's front edge.
- Drill: centre drill depth from the front face, programmed as entered.
- Cone (countersink / flare): mouth diameter at the face, angle from the axis and an optional
  blend radius into the bore or OD listed right after it.
- Turn part around: every feature after it is machined in the SECOND clamping, measured from the
  finished back face (Z0 = back face). The part-off leaves the back-face stock; the second
  clamping is written after the first one's M30, as in the proven programs (sequence search).
  It uses the same turret tools and cutting values as the first clamping. Grooves and threads
  after it are cut in the second clamping (positions from the back face); a groove must be
  below the OD it is cut in (outside grooves only).
"""

import math
import re
from dataclasses import dataclass, field, replace
from typing import Any

from app.gcode.backplot import backplot
from app.services.feature_tables import arrange_features

# ------------------------------------------------------------------ operations and settings


@dataclass(frozen=True)
class Param:
    key: str
    label: str
    unit: str
    kind: str = "num"  # num | int | choice
    choices: tuple[str, ...] = ()
    hint: str = ""


@dataclass(frozen=True)
class OpSpec:
    key: str
    label: str
    tool_types: tuple[str, ...]  # allowed machine tool types; () = no tool
    proven_kinds: tuple[str, ...]  # proven-program tool kinds to learn values from
    params: tuple[Param, ...]


RPM = Param("rpm", "Spindle speed (G97)", "rpm", "int")
FEED = Param("feed", "Feed", "mm/rev")

OPS: tuple[OpSpec, ...] = (
    OpSpec(
        "general",
        "General",
        (),
        (),
        (
            Param(
                "clearance",
                "Clearance from the part",
                "mm",
                hint="Rapid moves stop this far from the stock (e.g. Z2.0).",
            ),
            Param("spindle_direction", "Spindle direction", "", "choice", ("M3", "M4")),
            Param(
                "part_off",
                "Part off from bar at the end",
                "",
                "choice",
                ("yes", "no"),
                hint="Bar stock: yes. Cut blanks: no.",
            ),
            Param(
                "grip",
                "Grip length in the chuck jaws",
                "mm",
                hint="How much of the part the jaws hold (the blank's back end, or the finished "
                "front end after turning it around). The clamped side is never cut there.",
            ),
        ),
    ),
    OpSpec(
        "drill",
        "Drill (G74 peck)",
        ("drill",),
        ("drill",),
        (RPM, FEED, Param("peck", "Peck depth", "mm"), Param("retract", "Peck retract", "mm")),
    ),
    OpSpec(
        "rough",
        "Face and rough turn (G71)",
        ("od_rough", "od_finish"),
        ("od_rough",),
        (
            RPM,
            Param("feed", "Roughing feed", "mm/rev"),
            Param("depth_of_cut", "Depth of cut per side", "mm"),
            Param("retract", "Retract", "mm"),
            Param("finish_allow_x", "Finish allowance X (on diameter)", "mm"),
            Param("finish_allow_z", "Finish allowance Z", "mm"),
            Param(
                "face_stock",
                "Stock on the front face",
                "mm",
                hint="How far the bar sticks out past the finished face Z0.",
            ),
        ),
    ),
    OpSpec(
        "finish",
        "Finish turn (G70)",
        ("od_finish", "od_rough"),
        ("od_finish",),
        (RPM, Param("feed", "Finishing feed", "mm/rev")),
    ),
    OpSpec(
        "bore",
        "Rough and finish bore (G71/G70)",
        ("bore",),
        ("bore",),
        (
            RPM,
            Param("feed", "Roughing feed", "mm/rev"),
            Param("finish_feed", "Finishing feed", "mm/rev"),
            Param("depth_of_cut", "Depth of cut per side", "mm"),
            Param("retract", "Retract", "mm"),
            Param("finish_allow_x", "Finish allowance X (on diameter)", "mm"),
            Param("finish_allow_z", "Finish allowance Z", "mm"),
        ),
    ),
    OpSpec(
        "groove",
        "Grooves (plunge)",
        ("groove", "parting"),
        ("groove",),
        (
            RPM,
            Param("feed", "Plunge feed", "mm/rev"),
            Param("width", "Insert width", "mm"),
            Param(
                "ref_edge",
                "Tool Z offset set on",
                "",
                "choice",
                ("left", "right"),
                hint="Left = chuck-side edge of the insert, right = front-side edge.",
            ),
        ),
    ),
    OpSpec(
        "id_groove",
        "Bore grooves (internal plunge)",
        ("id_groove",),
        (),
        (
            RPM,
            Param("feed", "Plunge feed", "mm/rev"),
            Param("width", "Insert width", "mm"),
            Param(
                "ref_edge",
                "Tool Z offset set on",
                "",
                "choice",
                ("left", "right"),
                hint="Left = chuck-side edge of the insert, right = front-side edge.",
            ),
        ),
    ),
    OpSpec(
        "thread",
        "Thread (G76)",
        ("thread",),
        ("thread",),
        (
            RPM,
            Param("first_depth", "First cut depth", "mm"),
            Param("min_depth", "Minimum cut depth", "mm"),
            Param("finish_allowance", "Finish allowance", "mm"),
            Param("finish_passes", "Finishing passes", "", "int"),
        ),
    ),
    OpSpec(
        "face_groove",
        "Face groove (G74, axial blade)",
        ("face_groove",),
        (),
        (
            RPM,
            Param("feed", "Plunge feed", "mm/rev"),
            Param("width", "Insert width (radial)", "mm"),
            Param("peck", "Peck depth", "mm"),
            Param("retract", "Peck retract", "mm"),
            Param(
                "ref_edge",
                "Tool X offset set on",
                "",
                "choice",
                ("outer", "inner"),
                hint="Outer = the blade edge nearer the outside diameter, inner = nearer the axis.",
            ),
        ),
    ),
    OpSpec(
        "back",
        "Second clamping (part turned around)",
        (),
        (),
        (
            Param(
                "face_stock",
                "Stock on the back face",
                "mm",
                hint="Left on the back by the part-off (or the blank), faced off after turning.",
            ),
        ),
    ),
    OpSpec(
        "part",
        "Part off",
        ("parting",),
        ("parting",),
        (
            RPM,
            Param("feed", "Parting feed", "mm/rev"),
            Param("width", "Blade width", "mm"),
            Param(
                "ref_edge",
                "Tool Z offset set on",
                "",
                "choice",
                ("left", "right"),
                hint="Left = chuck-side edge of the blade, right = front-side edge.",
            ),
        ),
    ),
)
OP_BY_KEY = {o.key: o for o in OPS}
ZERO_OK = frozenset({"finish_allow_x", "finish_allow_z", "face_stock", "finish_passes"})


# ------------------------------------------------------------------ geometry from the table


class GeometryError(ValueError):
    pass


@dataclass
class Corner:
    chamfer: tuple[float, float] | None = None  # (axial, radial)
    radius: float | None = None
    cone: tuple[float, float, float] | None = None  # (mouth diameter, angle deg, blend radius)

    def cone_points(self, dia: float, z: float) -> tuple[float, float, float, float]:
        """(x, z) where the cone line meets the blend arc, then where the arc meets the step."""
        assert self.cone is not None
        mouth, ang, r = self.cone
        a = math.radians(ang)
        arc_rad, arc_ax = r * (1 - math.cos(a)), r * math.sin(a)
        line_rad = abs(mouth - dia) / 2 - arc_rad
        line_ax = line_rad / math.tan(a)
        sign = 1 if dia > mouth else -1
        x1 = mouth + sign * 2 * line_rad
        return x1, z - line_ax, dia, z - line_ax - arc_ax


@dataclass
class Step:
    dia: float  # the diameter cut (middle of the tolerance); a taper's diameter at z_back
    z_front: float
    z_back: float
    corner: Corner = field(default_factory=Corner)
    nominal: float | None = None  # the drawing's nominal size
    front: float | None = None  # a taper's diameter at z_front (None: a plain cylinder)
    fillet: float | None = None  # inside radius at the back end: the root of the next shoulder

    @property
    def d0(self) -> float:
        """Diameter at the front of the step (where its corner is)."""
        return self.dia if self.front is None else self.front

    def dia_at(self, z: float) -> float:
        """Diameter at Z on this step (straight line along a taper)."""
        if self.front is None or self.z_front == self.z_back:
            return self.dia
        t = (self.z_front - z) / (self.z_front - self.z_back)
        return self.front + (self.dia - self.front) * min(1.0, max(0.0, t))


@dataclass
class Groove:
    dia: float
    width: float
    position: float
    internal: bool = False  # in the bore wall (internal grooving bar), else in the OD
    entry: float = 0.0  # inside: smallest hole the bar passes on its way in; outside: host OD


@dataclass
class Thread:
    size: str
    major: float
    pitch: float
    length: float
    z_start: float
    turned: float | None = None  # OD set to the class's major middle (no drawing tolerance)
    cls: str = "6g"  # ISO 965 tolerance class
    cls_given: bool = True  # False: not on the drawing (or not an external class), 6g assumed


@dataclass
class FaceGroove:
    """A ring groove cut into an end face along Z (O-ring groove), straight walls."""

    outer: float  # outer diameter
    inner: float  # inner diameter
    depth: float  # axial depth into the face
    end: str  # "front" (first clamping) or "back" (second clamping)
    note: str = ""


@dataclass
class BackSide:
    """The second clamping: Z0 = finished back face, Z negative towards the chuck."""

    od: list[Step]
    bores: list[Step]
    drill: tuple[float, float] | None
    grooves: list[Groove] = field(default_factory=list)  # positions from the back face
    threads: list[Thread] = field(default_factory=list)  # z_start from the back face


@dataclass
class Geometry:
    material: str
    bar: float
    length: float
    od: list[Step]
    bores: list[Step]
    drill: tuple[float, float] | None  # (diameter, depth)
    grooves: list[Groove]
    threads: list[Thread]
    notes: list[str] = field(default_factory=list)  # standard choices the drawing does not give
    start_x: float | None = None  # rapid X known to clear the bar (when the bar size is unknown)
    part_off_end_x: float | None = None
    hole_x: float | None = None
    max_turn_z: float | None = None
    max_turn_source: str = ""
    back: BackSide | None = None
    face_grooves: list[FaceGroove] = field(default_factory=list)

    def needed_ops(self, part_off: bool | None) -> list[str]:
        ops = ["general"]
        b = self.back
        if self.drill or (b and b.drill):
            ops.append("drill")
        ops.append("rough")  # always faces the front
        if self.od or (b and b.od):
            ops.append("finish")
        if self.bores or (b and b.bores):
            ops.append("bore")
        every = self.grooves + (b.grooves if b else [])
        if any(not g.internal for g in every):
            ops.append("groove")
        if any(g.internal for g in every):
            ops.append("id_groove")
        if self.threads or (b and b.threads):
            ops.append("thread")
        if self.face_grooves:
            ops.append("face_groove")
        if b:
            ops.append("back")
        if part_off is not False:
            ops.append("part")
        return ops

    def through_hole(self) -> float | None:
        """Diameter of a hole that runs through the part after the first clamping."""
        if self.bores and -self.bores[-1].z_back >= self.length - 1e-9:
            return self.bores[-1].dia
        if self.drill and self.drill[1] >= self.length - 1e-9:
            return self.drill[0]
        return None


def _val(cell: dict[str, Any] | None) -> Any:
    v = None if cell is None else cell.get("value")
    return None if v == "" else v


def _num(cell: dict[str, Any] | None, what: str, problems: list[str]) -> float:
    v = _val(cell)
    if isinstance(v, bool) or not isinstance(v, int | float):
        problems.append(f"{what}: not entered.")
        return math.nan
    return float(v)


@dataclass
class Fallback:
    """Real values from the proven program for the same part, used where the drawing is silent."""

    program: str
    drill: tuple[float | None, float] | None = None
    drill_source: str = ""
    hole_x: float | None = None  # an X known to be inside the drilled hole (when its size is not)
    max_turn_z: float | None = None  # how deep the first clamping turns the OD (chuck limit)
    max_turn_source: str = ""
    approach_x: float | None = None
    approach_source: str = ""
    part_off_end_x: float | None = None


BORE_STOCK = 2.0  # mm on the diameter left by the drill for the boring bar
MIN_DRILL = 3.0


def standard_drill(
    smallest_bore: float, deepest_bore: float, length: float
) -> tuple[float, float] | None:
    """(diameter, depth) of a standard drill for a bore the drawing shows only finished: the
    largest 0.5 mm size leaving BORE_STOCK to bore; through the part when the bore goes through
    (plus the drill point), else as deep as the deepest bore plus the point."""
    dia = math.floor((smallest_bore - BORE_STOCK) * 2 + 1e-9) / 2
    if dia < MIN_DRILL:
        return None
    point = round(0.3 * dia, 1)  # 118 deg point length
    through = deepest_bore >= length - 1e-6
    depth = (length + point + 1.0) if through else (deepest_bore + point)
    return dia, round(depth, 1)


def _mid(cells: dict[str, Any], nominal: float) -> float:
    """Middle of the tolerance band (the proven programs cut there), else the nominal."""
    tp, tm = _val(cells.get("tol_plus")), _val(cells.get("tol_minus"))
    if isinstance(tp, int | float) and isinstance(tm, int | float) and not math.isnan(nominal):
        return round(nominal + (float(tp) + float(tm)) / 2, 3)
    return nominal


Side = tuple[
    list[Step],
    list[Step],
    tuple[float, float] | None,
    list[Groove],
    list[tuple[int, dict[str, Any]]],
]


def _parse_side(
    feats: list[dict[str, Any]],
    first_n: int,
    p: list[str],
    *,
    back: bool,
    notes: list[str] | None = None,
    face_grooves: list["FaceGroove"] | None = None,
) -> Side:
    """One clamping's features, measured from its own finished face (Z0). A face groove row is
    cut into this clamping's face; it is not part of the profile (a corner waits past it)."""
    face_word = "back" if back else "front"
    od: list[Step] = []
    bores: list[Step] = []
    drill: tuple[float, float] | None = None
    grooves: list[Groove] = []
    threads_raw: list[tuple[int, dict[str, Any]]] = []
    pending: Corner | None = None
    pending_n = 0
    z_od = 0.0
    bore_depth = 0.0
    last: Step | None = None  # the step a fillet row (right after it) belongs to
    for n, f in enumerate(feats, start=first_n):
        t, c = f["type"], f["fields"]
        name = f"Feature {n}"
        if t == "fillet":
            r = _num(c.get("radius"), f"{name} fillet radius", p)
            if last is None or pending is not None:
                p.append(
                    f"{name}: a fillet must come right after the OD or bore step whose end it "
                    "rounds (the root of the next shoulder)."
                )
            elif last.front is not None:
                p.append(f"{name}: a fillet at the end of a taper is not supported.")
            elif not math.isnan(r):
                if r <= 0:
                    p.append(f"{name}: fillet radius must be above 0.")
                else:
                    last.fillet = r
            last = None
            continue
        last = None
        if t in ("chamfer", "radius", "cone"):
            if pending is not None:
                p.append(f"{name}: two corner features in a row (feature {pending_n} too).")
            pending_n = n
            if t == "chamfer":
                size = _num(c.get("size"), f"{name} chamfer size", p)
                ang = _num(c.get("angle"), f"{name} chamfer angle", p)
                if not math.isnan(ang) and not 0 < ang < 90:
                    p.append(f"{name}: chamfer angle must be between 0 and 90 degrees.")
                    ang = math.nan
                pending = Corner(chamfer=(size, size * math.tan(math.radians(ang))))
            elif t == "radius":
                pending = Corner(radius=_num(c.get("radius"), f"{name} radius", p))
            else:
                mouth = _mid(c, _num(c.get("diameter"), f"{name} cone mouth diameter", p))
                ang = _num(c.get("angle"), f"{name} cone angle", p)
                if not math.isnan(ang) and not 0 < ang < 90:
                    p.append(f"{name}: cone angle must be between 0 and 90 degrees.")
                    ang = math.nan
                r = _val(c.get("radius"))
                blend = float(r) if isinstance(r, int | float) and not isinstance(r, bool) else 0.0
                if blend < 0:
                    p.append(f"{name}: cone blend radius cannot be below 0.")
                pending = Corner(cone=(mouth, ang, blend))
            continue
        if t == "face_groove":
            # cut to the middle of the depth tolerance (the proven program for 3227C07701 finishes
            # its 2.79 +0.13 groove at Z-2.85)
            depth = _mid(c, _num(c.get("depth"), f"{name} face groove depth", p))
            outer = _num(c.get("outer_diameter"), f"{name} face groove outer Ø", p)
            inner = _num(c.get("inner_diameter"), f"{name} face groove inner Ø", p)
            if not any(math.isnan(v) for v in (outer, inner, depth)):
                if not 0 < inner < outer or depth <= 0:
                    p.append(f"{name}: face groove inner Ø must be below the outer, depth above 0.")
                elif face_grooves is not None:
                    face_grooves.append(FaceGroove(outer, inner, depth, face_word))
                    if notes is not None:
                        notes.append(
                            f"{name}: face groove cut with straight walls to Z{fmt(-depth)} "
                            "(middle of the depth tolerance). Wall angles and corner radii on the "
                            "drawing are not cut: check them, or finish them by hand."
                        )
            continue
        corner, pending = (pending or Corner()), None
        if t == "taper":
            n0 = _num(c.get("diameter_start"), f"{name} taper front diameter", p)
            n1 = _num(c.get("diameter_end"), f"{name} taper end diameter", p)
            d0, d1 = _mid(c, n0), _mid(c, n1)
            ln = _num(c.get("length"), f"{name} taper length", p)
            if not (math.isnan(d0) or math.isnan(d1)):
                if d1 <= d0:
                    p.append(
                        f"{name}: the taper must grow toward the chuck (front {n0:g}, end {n1:g})."
                        + ("" if back else " Turn the part around for a taper the other way.")
                    )
                if od and d0 < od[-1].dia - 1e-9:
                    p.append(
                        f"{name}: the taper starts at {n0:g}, smaller than the step before it "
                        f"({od[-1].dia:g}). Diameters must grow towards the chuck in one clamping."
                    )
            ang = _val(c.get("angle"))
            if isinstance(ang, int | float) and not math.isnan(ln) and ln > 0 and n1 > n0:
                drawn = math.degrees(math.atan((n1 - n0) / 2 / ln))
                if abs(drawn - float(ang)) > 0.05 and notes is not None:
                    notes.append(
                        f"{name}: the drawing's {float(ang):g}° per side does not match "
                        f"Ø{n0:g} to Ø{n1:g} over {ln:g} ({drawn:.2f}°). The program cuts the "
                        "diameters; check which governs with the designer."
                    )
            od.append(Step(d1, -z_od, -(z_od + ln), corner, n1, front=d0))
            last = od[-1]
            z_od += ln
        elif t == "od":
            nom = _num(c.get("diameter"), f"{name} OD diameter", p)
            d = _mid(c, nom)
            ln = _num(c.get("length"), f"{name} OD length", p)
            # A plain step may carry on at a taper's end size (same nominal on the drawing,
            # e.g. a 2° taper to Ø21.30, then Ø21.30 0/-0.02 x 17): the taper then ends at the
            # step's cut size, so the contour has no step down (G71 needs it monotonic).
            prev = od[-1] if od else None
            continues = (
                prev is not None
                and prev.front is not None
                and prev.nominal is not None
                and not math.isnan(nom)
                and abs(nom - prev.nominal) < 0.011
            )
            if continues and prev is not None and d < prev.dia:
                od[-1] = replace(prev, dia=max(d, prev.d0))
            if od and d <= od[-1].dia and not continues:
                p.append(
                    f"{name}: OD {d:g} is not bigger than the step before it ({od[-1].dia:g}). "
                    "Diameters must grow towards the chuck in one clamping"
                    + ("." if back else "; add 'Turn part around' for the other end.")
                )
            od.append(Step(d, -z_od, -(z_od + ln), corner, nom))
            last = od[-1]
            z_od += ln
        elif t == "bore":
            d = _mid(c, _num(c.get("diameter"), f"{name} bore diameter", p))
            depth = _num(c.get("depth"), f"{name} bore depth", p)
            if bores and d >= bores[-1].dia:
                p.append(f"{name}: bores must get smaller going in (largest first).")
            if depth <= bore_depth:
                p.append(f"{name}: bore depth must be deeper than the bore before it.")
            bores.append(Step(d, -bore_depth, -depth, corner))
            last = bores[-1]
            bore_depth = depth
        elif t == "drill":
            if drill is not None:
                p.append(f"{name}: only one drill per clamping is supported.")
            drill = (
                _num(c.get("diameter"), f"{name} drill diameter", p),
                _num(c.get("depth"), f"{name} drill depth", p),
            )
        elif t in ("groove", "bore_groove"):
            what = "bore groove" if t == "bore_groove" else "groove"
            grooves.append(
                Groove(
                    _mid(c, _num(c.get("diameter"), f"{name} {what} diameter", p)),
                    _num(c.get("width"), f"{name} {what} width", p),
                    _num(c.get("position"), f"{name} {what} position", p),
                    internal=t == "bore_groove",
                )
            )
        elif t == "thread":
            threads_raw.append((n, c))
        elif t == "face":
            pos = _num(c.get("position"), f"{name} face position", p)
            if not math.isnan(pos) and pos != 0:
                p.append(
                    f"{name}: only the {face_word} face (position 0) is faced; shoulders come "
                    "from the OD steps."
                )
        elif t == "flip":
            continue
        if (corner.chamfer or corner.radius or corner.cone) and t not in ("od", "bore", "taper"):
            p.append(
                f"Feature {pending_n}: a chamfer/radius/cone must be followed by an OD or bore."
            )
    if pending is not None:
        p.append(f"Feature {pending_n}: a chamfer/radius/cone must be followed by an OD or bore.")
    return od, bores, drill, grooves, threads_raw


def _threads(raw: list[tuple[int, dict[str, Any]]], od: list[Step], p: list[str]) -> list[Thread]:
    out: list[Thread] = []
    for n, c in raw:
        tsize = str(_val(c.get("size")) or "").upper().replace(" ", "")
        m = re.fullmatch(r"M(\d+(?:\.\d+)?)(?:X[\d.]+)?", tsize)
        if not m:
            p.append(
                f"Feature {n}: thread size '{tsize}' - only metric threads (M..) are supported."
            )
            continue
        major = float(m.group(1))
        pitch = _num(c.get("pitch"), f"Feature {n} thread pitch", p)
        tl = _num(c.get("length"), f"Feature {n} thread length", p)
        step = next((s for s in od if abs((s.nominal or s.dia) - major) < 0.011), None)
        if step is None:
            p.append(f"Feature {n}: no OD step of diameter {major:g} to cut the {tsize} thread on.")
            continue
        raw_cls = str(_val(c.get("tol_class")) or "").replace(" ", "")
        cm = re.fullmatch(r"([4-8])([efgh])", raw_cls)
        cls = cm.group(0) if cm else "6g"  # ISO 965 medium fit when not (or wrongly) given
        turned = None
        if step.front is None and abs(step.dia - major) < 1e-9 and pitch > 0:
            # no tolerance on the drawing: turn the thread OD to the middle of its major band
            es, td, _ = iso_external(major, pitch, cls)
            step.dia = turned = round(major + es - td / 2, 3)
        out.append(Thread(tsize, major, pitch, tl, step.z_front, turned, cls, bool(cm)))
    return out


_ISO_RANGES = (  # ISO 965-1 nominal diameter ranges (mm) for the tolerance formulae
    (0.99, 1.4),
    (1.4, 2.8),
    (2.8, 5.6),
    (5.6, 11.2),
    (11.2, 22.4),
    (22.4, 45.0),
    (45.0, 90.0),
    (90.0, 180.0),
    (180.0, 355.0),
)


_ES_BASE = {"e": 50.0, "f": 30.0, "g": 15.0}  # es = -(base + 11 P) um; h: es = 0
_TD2_GRADE = {4: 0.63, 5: 0.8, 6: 1.0, 7: 1.25, 8: 1.6}  # x Td2(6)
_TD_GRADE = {4: 0.63, 5: 0.63, 6: 1.0, 7: 1.0, 8: 1.6}  # x Td(6) (major: grades 4, 6, 8)


def iso_external(d: float, pitch: float, cls: str = "6g") -> tuple[float, float, float]:
    """ISO 965-1 external metric thread of class e.g. '6g', mm: (fundamental deviation es, major
    diameter tolerance Td, pitch diameter tolerance Td2)."""
    grade, letter = int(cls[0]), cls[1]
    es = -(_ES_BASE[letter] + 11 * pitch) / 1000 if letter in _ES_BASE else 0.0
    td = (180 * pitch ** (2 / 3) - 3.15 / math.sqrt(pitch)) / 1000 * _TD_GRADE[grade]
    lo, hi = next(((a, b) for a, b in _ISO_RANGES if a < d <= b), (d, d))
    td2 = 90 * pitch**0.4 * math.sqrt(lo * hi) ** 0.1 / 1000 * _TD2_GRADE[grade]
    return es, td, td2


def read_geometry(
    data: dict[str, Any], fallback: Fallback | None = None
) -> tuple[Geometry | None, list[str]]:
    """Turn the feature table values into turned geometry, or list what is wrong or missing."""
    p: list[str] = []
    notes: list[str] = []
    h = data.get("header", {})
    material = str(_val(h.get("material_grade")) or "")
    if not material:
        p.append("Material grade: not entered.")
    bar_given = _val(h.get("bar_diameter")) not in (None, "")
    start_x: float | None = None
    if not bar_given and fallback and fallback.approach_x:
        bar = math.nan  # unknown: rapid moves use the proven program's clear X instead
        start_x = fallback.approach_x
        notes.append(
            f"Bar size not entered: start X{fmt(start_x)} taken from {fallback.approach_source}, "
            "where it clears the bar."
        )
    else:
        bar = _num(h.get("bar_diameter"), "Bar diameter", p)
    length = _num(h.get("overall_length"), "Overall length", p)

    # rows in the order the program needs, whatever order the table has them in
    feats = arrange_features(list(data.get("features", [])))
    flips = [i for i, f in enumerate(feats) if f.get("type") == "flip"]
    if len(flips) > 1:
        p.append("'Turn part around' can only be used once (two clampings).")
    cut = flips[0] if flips else len(feats)
    face_grooves: list[FaceGroove] = []  # rows "face_groove": in the face of their clamping
    front = _parse_side(feats[:cut], 1, p, back=False, notes=notes, face_grooves=face_grooves)
    od, bores, drill, grooves, threads_raw = front
    back: BackSide | None = None
    if flips:
        b_od, b_bores, b_drill, b_grooves, b_threads = _parse_side(
            feats[cut + 1 :], cut + 2, p, back=True, notes=notes, face_grooves=face_grooves
        )
        if not (
            b_od
            or b_bores
            or b_drill
            or b_grooves
            or b_threads
            or any(f.end == "back" for f in face_grooves)
        ):
            notes.append("Second clamping: the back face is faced to length only.")
        back = BackSide(b_od, b_bores, b_drill, b_grooves)
        # a thread at the back end sits on a back OD step, or on the front OD where the first
        # clamping turned it right to the back end (its end step, seen from the back face)
        reach = list(b_od)
        if od and -od[-1].z_back >= length - 1e-9:
            reach.append(Step(od[-1].dia, 0.0, od[-1].z_front, Corner(), od[-1].nominal))
        back.threads = _threads(b_threads, reach, p)

    threads = _threads(threads_raw, od, p)

    if p:
        return None, p

    if bores and drill is None and fallback and fallback.drill:
        fdia, fdepth = fallback.drill
        if fdia is not None:
            drill = (fdia, fdepth)
            notes.append(
                f"Drill D{fmt(fdia)} to depth {fmt(fdepth)} taken from {fallback.drill_source} "
                "(the drawing shows only the finished bore)."
            )
        elif fallback.hole_x is not None:
            drill = (fallback.hole_x, fdepth)
            notes.append(
                f"Drill to depth {fmt(fdepth)} as in {fallback.drill_source}; its size is not "
                f"written there, so the program treats the hole as X{fmt(fallback.hole_x)}, where "
                f"{fallback.program} faces inside it."
            )
    # The second clamping bores (or grooves the bore) from the back face: its boring bar needs a
    # hole there. A bore that goes right through is drilled through from the front, small
    # enough for every bore of both ends. A blind bore in the back face (a recess) is drilled
    # from the back in the second clamping, only as deep as the recess: drilling it from the
    # front would run the drill through the front end of the part (e.g. a 20 mm hole through
    # a 12 mm threaded stud).
    back_needs_hole = (
        back is not None
        and back.drill is None
        and (bool(back.bores) or any(g.internal for g in back.grooves))
    )
    back_blind = (
        back_needs_hole
        and back is not None
        and bool(back.bores)
        and -back.bores[-1].z_back + (-bores[-1].z_back if bores else 0.0) < length - 1e-9
    )  # a back recess that does not meet a front bore
    through_needed = back_needs_hole and not back_blind
    if (bores or through_needed) and drill is None:
        smallest = [s.dia for s in bores] + (
            [s.dia for s in back.bores] if back and through_needed else []
        )
        hole_for = min(smallest) if smallest else None
        if hole_for is None and back is not None:  # only a bore groove: from its bore size
            hole_for = min(g.dia for g in back.grooves if g.internal) - 2.0
        deepest = length if through_needed else -bores[-1].z_back
        drill = standard_drill(hole_for, deepest, length) if hole_for else None
        if drill is not None:
            why = (
                "through the part, so the second clamping can bore from the back"
                if through_needed
                else "the drawing shows only the finished bore"
            )
            notes.append(
                f"Drill D{fmt(drill[0])} to depth {fmt(drill[1])}: standard choice, {why} "
                f"(largest 0.5 mm drill leaving at least {BORE_STOCK / 2:g} mm a side to bore). "
                "Check the drill on the machine."
            )
    short = drill is None or drill[1] < length - 1e-9
    if back is not None and back_needs_hole and back.bores and short:
        # the first side's drill (from the drawing or the proven program) stops short:
        # drill the back too, no bigger than the front hole it runs into
        depth_b = -back.bores[-1].z_back
        own = standard_drill(min(s.dia for s in back.bores), depth_b, length)
        if own is not None:
            dia = min(own[0], drill[0]) if drill else own[0]
            if back_blind:
                # a recess with a flat floor: drill only to the floor (flat-bottom U drill), so
                # no drill point runs on into the thinner part beyond it
                back.drill = (dia, round(depth_b, 1))
                notes.append(
                    f"Second clamping: drill D{fmt(dia)} to depth {fmt(depth_b)} from the back "
                    f"face for the D{fmt(back.bores[-1].dia)} x {fmt(depth_b)} recess, then bore "
                    "it. Use a flat-bottom (U) drill: a pointed drill leaves a cone in the floor. "
                    "Check the drill on the machine."
                )
            else:
                back.drill = (dia, own[1])
                notes.append(
                    f"Second clamping: drill D{fmt(dia)} to depth {fmt(own[1])} from the back "
                    "face (standard choice: the back bore needs a hole to start from, and the "
                    "first side's hole does not go through). Check the drill on the machine."
                )

    # checks that need every number
    if (bar_given and bar <= 0) or length <= 0:
        p.append("Bar diameter and overall length must be above 0.")
    limit_x = bar if bar_given else (start_x or math.inf)
    for i, s in enumerate(od):
        if s.dia >= limit_x:
            p.append(f"OD {s.dia:g} is bigger than the bar ({bar:g}).")
        _check_corner(s, od[i - 1].dia if i else 0.0, "OD", p, external=True)
    if od and -od[-1].z_back > length + 1e-9:
        p.append(
            f"The OD lengths add up to {-od[-1].z_back:g}, more than the overall length {length:g}."
        )
    _check_fillets(od, "OD", limit_x, p, external=True)
    _check_fillets(bores, "Bore", drill[0] if drill else 0.0, p, external=False)
    if bores:
        if drill is None:
            p.append("A bore needs a drill feature first (the hole to bore from).")
        else:
            if bores[-1].dia <= drill[0]:
                p.append("The smallest bore must be bigger than the drill.")
            if drill[1] < -bores[-1].z_back:
                p.append("The drill must be at least as deep as the deepest bore.")
        if od and bores[0].dia >= od[0].d0:
            p.append("The bore is not smaller than the front OD.")
        for i, s in enumerate(bores):
            outer = bores[i - 1].dia if i else (od[0].dia if od else limit_x)
            _check_corner(s, outer, "Bore", p, external=False)
    if drill and (drill[0] <= 0 or drill[1] <= 0):
        p.append("Drill diameter and depth must be above 0.")
    for g in grooves:
        if g.internal:
            reaches = drill is not None and drill[1] >= g.position + g.width - 1e-9
            hole = drill[0] if drill is not None and reaches else None
            _check_bore_groove(g, bores, hole, _groove_host(g, od, limit_x), length, p, "")
        else:
            _check_groove(g, _groove_host(g, od, limit_x), length, p, "")
    for t in threads:
        if t.pitch <= 0 or t.length <= 0:
            p.append(f"Thread {t.size}: pitch and length must be above 0.")
    _check_walls(od, back, bores, drill, length, p)
    geo = Geometry(material, bar, length, od, bores, drill, grooves, threads, notes, start_x)
    geo.face_grooves = face_grooves
    if back is not None:
        _check_back(back, geo, limit_x, p)
    _check_face_grooves(geo, back, limit_x, p)
    if p:
        return None, p
    geo.back = back
    geo.part_off_end_x = fallback.part_off_end_x if fallback else None
    geo.hole_x = fallback.hole_x if fallback else None
    geo.max_turn_z = fallback.max_turn_z if fallback else None
    geo.max_turn_source = fallback.max_turn_source if fallback else ""
    return geo, []


MIN_WALL = 0.5  # mm a side between a hole and the outside (thin sleeves run near 1 mm)


def _check_walls(
    od: list[Step],
    back: BackSide | None,
    bores: list[Step],
    drill: tuple[float, float] | None,
    length: float,
    p: list[str],
) -> None:
    """No drill or bore may break out through the outside: every hole must stay MIN_WALL inside
    the turned OD over its whole depth. Front frame: Z0 = front face, Z negative to the back;
    a back-side Z (from the back face) is -length - z in the front frame."""
    outside: list[tuple[float, float, float]] = []  # (z_hi, z_lo, smallest dia)
    for s in od:
        outside.append((s.z_front, s.z_back, min(s.d0, s.dia)))
    if back is not None:
        for s in back.od:
            outside.append((-length - s.z_front, -length - s.z_back, min(s.d0, s.dia)))

    def check(dia: float, za: float, zb: float, what: str) -> None:
        hi, lo = max(za, zb), min(za, zb)
        ds = [d for a, b, d in outside if min(a, b) < hi - 1e-6 and max(a, b) > lo + 1e-6]
        if not ds:
            return
        o = min(ds)
        if (o - dia) / 2 < MIN_WALL - 1e-9:
            p.append(
                f"{what} would break through the D{fmt(o)} outside (wall "
                f"{fmt(max(0.0, (o - dia) / 2))} mm, at least {fmt(MIN_WALL)} needed). "
                "Check the hole size, its depth, and which face it is cut from."
            )

    if drill and drill[0] > 0:
        what = f"The D{fmt(drill[0])} front drill to depth {fmt(drill[1])}"
        check(drill[0], 0.0, -drill[1], what)
    for s in bores:
        check(s.dia, s.z_front, s.z_back, f"The D{fmt(s.dia)} bore")
    if back is not None:
        if back.drill and back.drill[0] > 0:
            check(
                back.drill[0],
                -length,
                -length + back.drill[1],
                f"The D{fmt(back.drill[0])} back drill to depth {fmt(back.drill[1])}",
            )
        for s in back.bores:
            check(s.dia, -length - s.z_front, -length - s.z_back, f"The back D{fmt(s.dia)} bore")


def _check_face_grooves(geo: Geometry, back: BackSide | None, limit_x: float, p: list[str]) -> None:
    """A face groove must lie on its face: inside the outside diameter, outside the hole."""
    hole = geo.through_hole()
    for fg in geo.face_grooves:
        if fg.end == "front":
            rim = geo.od[0].d0 if geo.od else limit_x
            bore = geo.bores[0].dia if geo.bores else (geo.drill[0] if geo.drill else None)
        else:
            rim = geo.od[-1].dia if geo.od and -geo.od[-1].z_back >= geo.length - 1e-9 else limit_x
            if back and back.od:
                rim = min(rim, back.od[0].d0)
            bore = back.bores[0].dia if back and back.bores else hole
        if fg.outer >= rim - 1e-9:
            p.append(f"Face groove Ø{fmt(fg.outer)}: not inside the {fg.end} face (Ø{fmt(rim)}).")
        if bore is not None and fg.inner <= bore + 1e-9:
            p.append(f"Face groove Ø{fmt(fg.inner)}: runs into the hole (Ø{fmt(bore)}).")
        if fg.depth >= geo.length:
            p.append(f"Face groove {fmt(fg.depth)} deep: deeper than the part.")


def _groove_host(g: Groove, od: list[Step], outside: float) -> float:
    """Diameter the groove is cut into: the OD step it lies on, else `outside`."""
    z_front, z_back = -g.position, -(g.position + g.width)
    host = next((s for s in od if s.z_front >= z_front and s.z_back <= z_back), None)
    return host.dia if host else outside


def _check_groove(g: Groove, outside: float, length: float, p: list[str], side: str) -> None:
    g.entry = outside  # outside groove: the OD it is cut in (the finishing pass comes up to it)
    if g.width <= 0:
        p.append(f"{side}Groove width must be above 0.")
    if g.dia >= outside:
        p.append(
            f"{side}Groove diameter {g.dia:g} is not below the diameter it is cut in "
            f"({outside:g}). Only outside (OD) grooves are made; a groove inside the bore needs "
            "an internal grooving tool and is not generated yet."
        )
    if g.position + g.width > length:
        p.append(f"{side}Groove at {g.position:g} runs past the end of the part.")


def _check_bore_groove(
    g: Groove,
    bores: list[Step],
    hole: float | None,
    outside: float,
    length: float,
    p: list[str],
    side: str,
) -> None:
    """A groove in the bore wall: bigger than the hole it is cut from, inside the OD, and the
    grooving bar must get there (`entry` = the smallest hole between the face and the groove)."""
    z_front, z_back = -g.position, -(g.position + g.width)
    host = next((s for s in bores if s.z_front >= z_front and s.z_back <= z_back), None)
    inside = host.dia if host else hole
    what = f"{side}Bore groove Ø{fmt(g.dia)}"
    if g.width <= 0:
        p.append(f"{what}: width must be above 0.")
    if g.position + g.width > length:
        p.append(f"{what} at {g.position:g} runs past the end of the part.")
    if inside is None:
        p.append(
            f"{what} at {g.position:g}: no bore or drilled hole reaches it in this clamping "
            "(enter the bore or drill it is cut from)."
        )
        return
    if g.dia <= inside + 1e-9:
        p.append(f"{what} is not bigger than the hole it is cut in (Ø{fmt(inside)}).")
    if g.dia >= outside - 1e-9:
        p.append(f"{what} breaks through the outside (Ø{fmt(outside)}).")
    passed = [s.dia for s in bores if s.z_front > z_back + 1e-9]
    if not host and hole is not None:
        passed.append(hole)
    g.entry = min([inside, *passed])


def _check_back(b: BackSide, geo: Geometry, limit_x: float, p: list[str]) -> None:
    """The second clamping must fit the part the first clamping leaves."""

    # what the first clamping left, seen from the back face (Z0 = back face)
    def mirror(ss: list[Step]) -> list[Step]:
        return [
            Step(s.dia, -(geo.length + s.z_back), -(geo.length + s.z_front), Corner(), s.nominal)
            for s in ss
        ]

    mirrored = mirror(geo.od)
    for g in b.grooves:
        outside = _groove_host(g, b.od, _groove_host(g, mirrored, limit_x))
        if g.internal:
            hole = b.drill[0] if b.drill else geo.through_hole()
            through_bore = bool(geo.bores) and -geo.bores[-1].z_back >= geo.length - 1e-9
            if not b.drill and not through_bore and geo.drill and hole is not None:
                # G74 drills to its tip: the full diameter ends a 118° point short of that
                full = geo.drill[1] - geo.drill[0] / 2 / math.tan(math.radians(59))
                if full < geo.length - 1e-9:
                    p.append(
                        f"Back: Bore groove Ø{fmt(g.dia)}: the Ø{fmt(geo.drill[0])} drill is full "
                        f"size only to {fmt(full)} (its point), short of the back face at "
                        f"{fmt(geo.length)}; the grooving bar cannot get in. Drill deeper (at "
                        f"least {fmt(geo.length + geo.drill[0] / 2 / math.tan(math.radians(59)))}"
                        ") or bore through."
                    )
                    continue
            # a bore from the front that runs right through counts, as seen from the back
            front = [s for s in mirror(geo.bores) if s.z_front >= -1e-9]
            _check_bore_groove(g, [*b.bores, *front], hole, outside, geo.length, p, "Back: ")
        else:
            _check_groove(g, outside, geo.length, p, "Back: ")
    for i, s in enumerate(b.od):
        if s.dia >= limit_x:
            p.append(f"Back OD {s.dia:g} is bigger than the bar.")
        _check_corner(s, b.od[i - 1].dia if i else 0.0, "back OD", p, external=True)
    if b.od and -b.od[-1].z_back > geo.length + 1e-9:
        p.append("The back OD lengths add up to more than the overall length.")
    _check_fillets(b.od, "back OD", limit_x, p, external=True)
    hole_b = b.drill[0] if b.drill else (geo.through_hole() or 0.0)
    _check_fillets(b.bores, "back bore", hole_b, p, external=False)
    if b.drill:
        if b.drill[0] <= 0 or b.drill[1] <= 0:
            p.append("Back drill diameter and depth must be above 0.")
        elif b.drill[1] > geo.length + 1e-9:
            p.append("The back drill is deeper than the part is long.")
    hole = b.drill[0] if b.drill else geo.through_hole()
    if b.bores:
        if hole is None:
            p.append(
                "A back bore needs a hole to start from: a drill in the second clamping, or a "
                "drill/bore through the whole part in the first."
            )
        elif b.bores[-1].dia < hole - 1e-9:
            p.append(f"The smallest back bore is smaller than the hole ({hole:g}) it starts from.")
        if -b.bores[-1].z_back > geo.length + 1e-9:
            p.append("A back bore is deeper than the part is long.")
        if b.od and b.bores[0].dia >= b.od[0].d0:
            p.append("The back bore is not smaller than the back OD.")
        for i, s in enumerate(b.bores):
            outer = b.bores[i - 1].dia if i else (b.od[0].dia if b.od else limit_x)
            _check_corner(s, outer, "back bore", p, external=False)


def _corner_start(s: Step, external: bool) -> float:
    """Diameter where the contour meets a step: the start of its front corner."""
    sign = 1 if external else -1
    if s.corner.chamfer:
        return s.d0 - sign * 2 * s.corner.chamfer[1]
    if s.corner.radius:
        return s.d0 - sign * 2 * s.corner.radius
    if s.corner.cone:
        return s.corner.cone[0]
    return s.d0


def _check_fillets(
    steps: list[Step], what: str, limit: float, p: list[str], *, external: bool
) -> None:
    """A fillet rounds the root of the shoulder at the back of its step: it must fit along the
    step (after the front corner) and up (OD) or down (bore) the shoulder to the next step."""
    sign = 1 if external else -1
    for i, s in enumerate(steps):
        r = s.fillet
        if not r:
            continue
        if r + _corner_len(s) > s.z_front - s.z_back + 1e-9:
            p.append(f"Fillet R{r:g} at the end of {what} {s.dia:g} is longer than the step.")
        nxt = _corner_start(steps[i + 1], external) if i + 1 < len(steps) else limit
        if math.isfinite(nxt) and sign * (nxt - (s.dia + sign * 2 * r)) < -1e-9:
            p.append(
                f"Fillet R{r:g} at the end of {what} {s.dia:g} is taller than the shoulder it "
                f"rounds (to {nxt:g})."
            )


def _check_corner(s: Step, other: float, what: str, p: list[str], *, external: bool) -> None:
    room = abs(s.d0 - other) / 2  # shoulder height available for the corner
    span = s.z_front - s.z_back
    if s.corner.cone:
        mouth, ang, r = s.corner.cone
        inward = mouth > s.d0 if not external else mouth < s.d0
        if not inward:
            side = "bigger" if not external else "smaller"
            p.append(f"Cone on {what} {s.dia:g}: the mouth must be {side} than the {what}.")
        elif math.isfinite(ang):
            x1, z1, _, z2 = s.corner.cone_points(s.d0, s.z_front)
            if (x1 - mouth) * (s.d0 - mouth) < -1e-9:
                p.append(f"Cone on {what} {s.dia:g}: the blend radius R{r:g} is too big.")
            if s.z_front - z2 >= span:
                p.append(f"Cone on {what} {s.dia:g} is longer than the step it is on.")
            if (external and mouth < other) or (not external and mouth > other):
                p.append(f"Cone on {what} {s.dia:g}: the mouth D{mouth:g} runs past D{other:g}.")
    if s.corner.chamfer:
        ax, rad = s.corner.chamfer
        if rad >= room or ax >= span:
            p.append(f"Chamfer on {what} {s.dia:g} is bigger than the step it is on.")
    if s.corner.radius and (s.corner.radius >= room or s.corner.radius >= span):
        p.append(f"Radius on {what} {s.dia:g} is bigger than the step it is on.")


# ------------------------------------------------------------------ program text


def _corner_len(s: Step) -> float:
    """Axial length of the corner (chamfer / radius / cone) at the front of a step."""
    c = s.corner
    if c.chamfer:
        return c.chamfer[0]
    if c.radius:
        return c.radius
    if c.cone:
        return s.z_front - c.cone_points(s.d0, s.z_front)[3]
    return 0.0


def drawing_profile(geo: Geometry) -> dict[str, Any]:
    """The finished first-clamping shape, for the simulator's compare with the drawing.

    Z is program Z (front face 0, negative towards the chuck); diameters are the cut sizes
    (middle of tolerance). Corners are given as their axial length so the compare skips them.
    """

    def steps(ss: list[Step]) -> list[dict[str, float]]:
        return [
            {
                "dia": s.dia,
                "dia_front": s.d0,
                "z_front": s.z_front,
                "z_back": s.z_back,
                "corner": _corner_len(s),
                "root": s.fillet or 0.0,
            }
            for s in ss
        ]

    return {
        "length": geo.length,
        "od": steps(geo.od),
        "bores": steps(geo.bores),
        "drill": {"dia": geo.drill[0], "depth": geo.drill[1]} if geo.drill else None,
        "grooves": [
            {"dia": g.dia, "z_front": -g.position, "z_back": -(g.position + g.width)}
            for g in geo.grooves
            if not g.internal
        ],
        "bore_grooves": [
            {"dia": g.dia, "z_front": -g.position, "z_back": -(g.position + g.width)}
            for g in geo.grooves
            if g.internal
        ],
        "threads": [
            {
                "major": t.major,
                "pitch": t.pitch,
                "z_front": t.z_start,
                "z_back": t.z_start - t.length,
            }
            for t in geo.threads
        ],
    }


def fmt(v: float) -> str:
    """FANUC number with a decimal point (parameter 3401 safe): 45.2, 0.0, -31.0."""
    s = f"{round(v, 3) + 0.0:.3f}".rstrip("0")
    if s.endswith("."):
        s += "0"
    return "0.0" if s in ("-0.0", "-0.") else s


def _comment(text: str) -> str:
    return re.sub(r"[^A-Z0-9 .,\-/+#*=&]", "", text.upper())[:60].strip()


@dataclass
class ToolInfo:
    tool_code: str
    tool_type: str
    description: str
    nose_radius: float | None


@dataclass
class Result:
    text: str | None
    problems: list[str]
    operations: list[dict[str, Any]]
    notes: list[str] = field(default_factory=list)


def generate(
    data: dict[str, Any],
    *,
    program_number: int,
    part_number: str,
    title: str,
    setup: dict[str, dict[str, Any]],
    tools: list[ToolInfo],
    rpm_max: int | None,
    table_ref: str = "",
    fallback: Fallback | None = None,
) -> Result:
    """Build the program. Returns the text, or problems listing exactly what is missing."""
    geo, problems = read_geometry(data, fallback)
    if not 1 <= program_number <= 9999:
        problems.append("Program number must be between 1 and 9999.")
    if geo is None:
        return Result(None, problems, [])

    general = setup.get("general", {})
    part_off_raw = general.get("part_off")
    part_off = None if part_off_raw in (None, "") else part_off_raw == "yes"
    if part_off is False:
        # A cut blank is held in the chuck: the OD can only be turned as far as the proven
        # program turns it in this clamping; the rest is the second clamping.
        if geo.max_turn_z is None and geo.od and -geo.od[-1].z_back >= geo.length - 1e-9:
            problems.append(
                "Cut blank: the OD runs the full length, but how far it can be turned before the "
                "chuck jaws is not known for this part. Turn it in two clampings."
            )
        elif geo.max_turn_z is not None:
            limit = -geo.max_turn_z
            full = bool(geo.od) and -geo.od[-1].z_back >= geo.length - 1e-9
            kept = [s for s in geo.od if s.z_front > limit + 1e-9]
            if kept and kept[-1].z_back < limit - 1e-9:
                k = kept[-1]
                kept[-1] = Step(k.dia_at(limit), k.z_front, limit, k.corner, k.nominal, k.front)
                geo.notes.append(
                    f"Cut blank held in the chuck: the OD is turned to Z{fmt(limit)} in this "
                    f"clamping, as in {geo.max_turn_source}; the rest is turned after turning the "
                    "part around (second clamping)."
                )
            geo.od = kept
            turned_back = -geo.back.od[-1].z_back if geo.back and geo.back.od else 0.0
            gap = geo.length + limit - turned_back  # limit is the (negative) Z turned to
            if full and gap > 1e-9:
                geo.notes.append(
                    f"{fmt(gap)} mm of the OD (Z{fmt(limit)} to Z{fmt(-(geo.length - turned_back))}"
                    " from the front) is turned in neither clamping. Check the blank size."
                )
    needed = geo.needed_ops(part_off)
    by_code = {t.tool_code: t for t in tools}
    vals: dict[str, dict[str, Any]] = {}
    for key in needed:
        spec = OP_BY_KEY[key]
        given = setup.get(key, {})
        v: dict[str, Any] = {}
        if spec.tool_types:
            code = str(given.get("tool_code") or "")
            tool = by_code.get(code)
            if not code:
                problems.append(f"{spec.label}: choose a tool.")
            elif tool is None:
                problems.append(f"{spec.label}: {code} is not in this machine's tool list.")
            elif tool.tool_type not in spec.tool_types:
                problems.append(
                    f"{spec.label}: {code} is a '{tool.tool_type}' tool, expected "
                    + " or ".join(spec.tool_types)
                    + "."
                )
            v["tool"] = tool
        for prm in spec.params:
            raw = given.get(prm.key)
            if raw is None or raw == "":
                problems.append(f"{spec.label}: {prm.label} not entered.")
                continue
            if prm.kind == "choice":
                if raw not in prm.choices:
                    problems.append(
                        f"{spec.label}: {prm.label} must be {' or '.join(prm.choices)}."
                    )
                    continue
                v[prm.key] = raw
                continue
            try:
                num = float(raw)
            except (TypeError, ValueError):
                problems.append(f"{spec.label}: {prm.label} must be a number.")
                continue
            if not math.isfinite(num) or num < 0 or (num == 0 and prm.key not in ZERO_OK):
                problems.append(f"{spec.label}: {prm.label} must be above 0.")
                continue
            if prm.kind == "int":
                if num != int(num):
                    problems.append(f"{spec.label}: {prm.label} must be a whole number.")
                    continue
                num = int(num)
            v[prm.key] = num
        if "rpm" in v and rpm_max is not None and v["rpm"] > rpm_max:
            problems.append(
                f"{spec.label}: {v['rpm']} rpm is above the machine maximum ({rpm_max} rpm)."
            )
        vals[key] = v
    if part_off is None:
        problems.append("General: Part off from bar at the end not entered.")
    if problems:
        return Result(None, problems, [])

    g = vals["general"]
    c = float(g["clearance"])
    if "rough" in vals and vals["rough"]["face_stock"] > c:
        problems.append("Clearance must be bigger than the stock on the front face.")
    back_stock = float(vals["back"]["face_stock"]) if geo.back else 0.0
    if back_stock > c:
        problems.append("Clearance must be bigger than the stock on the back face.")
    rough_tool: ToolInfo = vals["rough"]["tool"]
    back_hole = (geo.back.drill[0] if geo.back.drill else geo.through_hole()) if geo.back else 0.0
    if (geo.drill is None or back_hole is None) and rough_tool.nose_radius is None:
        problems.append(
            f"Enter the nose radius of {rough_tool.tool_code} on the Machines page "
            "(needed to face past the centre)."
        )
    if geo.back and geo.back.bores and back_hole is not None and back_hole - 2 * c <= 0:
        problems.append("The hole is too small to enter with the boring bar from the back.")
    for key in ("groove", "part"):
        if key in vals and vals[key]["width"] <= 0:
            problems.append(f"{OP_BY_KEY[key].label}: width must be above 0.")
    for gr in geo.grooves + (geo.back.grooves if geo.back else []):
        key = "id_groove" if gr.internal else "groove"
        kind = "bore groove" if gr.internal else "groove"
        if key in vals and vals[key]["width"] > gr.width + 1e-9:
            problems.append(
                f"The {kind} insert ({vals[key]['width']:g}) is wider than the {gr.width:g} groove."
            )
    if "face_groove" in vals:
        fv = vals["face_groove"]
        for fg in geo.face_grooves:
            if fv["width"] > (fg.outer - fg.inner) / 2 + 1e-9:
                problems.append(
                    f"The face groove blade ({fv['width']:g}) is wider than the "
                    f"{fmt((fg.outer - fg.inner) / 2)} mm face groove."
                )
    if "bore" in vals and geo.drill and geo.drill[0] - 2 * c <= 0:
        problems.append("The drill is too small to enter with the boring bar at this clearance.")
    if problems:
        return Result(None, problems, [])

    w = _Writer(c, g["spindle_direction"])
    # start X, outside the bar (or a proven clear X when the bar size is unknown)
    xs = geo.bar + 2 * c if geo.start_x is None else geo.start_x
    w.raw("%")
    w.raw(f"O{program_number:04d}({_comment(part_number + ' ' + title)})")
    w.raw("(GENERATED FROM THE CONFIRMED FEATURE TABLE)")
    if table_ref:
        w.raw(f"(TABLE {_comment(table_ref)})")
    bar_txt = f"BAR D{fmt(geo.bar)}" if geo.start_x is None else "BAR SIZE NOT ENTERED"
    w.raw(f"(MATERIAL {_comment(geo.material)} {bar_txt} PART L{fmt(geo.length)})")
    w.raw("(Z0 = FINISHED FRONT FACE. CHECK TOOL OFFSETS BEFORE RUNNING)")
    if part_off:
        # the jaws must be clear of the part-off blade: never cut the clamped side
        out = float(vals["rough"]["face_stock"]) + geo.length + back_stock
        out += float(vals["part"]["width"]) + c
        w.raw(f"(BAR OUT OF THE JAWS AT LEAST {fmt(out)} MM)")
    header_end = len(w.lines)

    ops = _OpLog(w)

    if geo.drill:
        d = vals["drill"]
        w.tool_start(d["tool"], d["rpm"], f"G0X0.0Z{fmt(c)}")
        w.raw(f"G74R{fmt(d['retract'])}")
        w.raw(f"G74Z{fmt(-geo.drill[1])}Q{round(d['peck'] * 1000)}F{fmt(d['feed'])}")
        w.raw(f"G0Z{fmt(c)}")
        w.tool_end()
        ops.append(_op("drill", d, f"Drill D{fmt(geo.drill[0])} to Z{fmt(-geo.drill[1])}"))

    r = vals["rough"]
    face_end = (
        geo.drill[0] - 2 * (rough_tool.nose_radius or 0.0)
        if geo.drill
        else -2 * (rough_tool.nose_radius or 0.0)
    )
    if geo.drill and geo.hole_x is not None and geo.hole_x < face_end:
        face_end = geo.hole_x  # where the proven program faces to: inside the hole
    w.tool_start(r["tool"], r["rpm"], f"G0X{fmt(xs)}Z{fmt(c)}")
    stock = float(r["face_stock"])
    fin_face = "finish" in vals and bool(geo.od)  # the finishing tool takes the last face cut
    rest = FACE_FINISH if fin_face else 0.0
    zs = _face_passes(stock, rest, r["depth_of_cut"])
    for z in zs:
        w.raw(f"G0Z{fmt(z)}")
        w.raw(f"G1X{fmt(face_end)}F{fmt(r['feed'])}")
        w.raw(f"G0X{fmt(xs)}Z{fmt(c)}")
    to = f"Z{fmt(zs[-1])}" if zs else "nothing (finish tool faces)"
    ops.append(_op("rough", r, f"Face to {to} in {len(zs)} pass(es) to X{fmt(face_end)}"))
    if geo.od:
        fin = vals["finish"]
        p, q = 100, 199
        w.raw(f"G71U{fmt(r['depth_of_cut'])}R{fmt(r['retract'])}")
        w.raw(f"G71P{p}Q{q}U{fmt(r['finish_allow_x'])}W{fmt(r['finish_allow_z'])}F{fmt(r['feed'])}")
        _profile(w, geo.od, p, q, xs, fin["feed"], external=True)
        w.raw(f"G0X{fmt(xs)}Z{fmt(c)}")
        w.tool_end()
        ops[-1]["summary"] += f"; rough OD profile N{p}-N{q}"
        w.tool_start(fin["tool"], fin["rpm"], f"G0X{fmt(xs)}Z{fmt(2 * c)}")
        fe = _finish_face(w, fin, geo.drill[0] if geo.drill else None, face_end, xs, c)
        w.raw(f"G42G0X{fmt(xs)}Z{fmt(c)}")
        w.raw(f"G70P{p}Q{q}")
        w.raw(f"G40G0X{fmt(xs)}Z{fmt(2 * c)}")
        w.tool_end()
        ops.append(
            _op("finish", fin, f"Finish face Z0.0 to X{fmt(fe)}; finish OD profile N{p}-N{q}")
        )
        _finish_note(geo, "OD finish", fin["feed"], fin["tool"])
        _fillet_note(geo, [*geo.od, *(geo.back.od if geo.back else [])], fin["tool"], "OD")
    else:
        w.tool_end()

    if geo.bores and geo.drill:
        b = vals["bore"]
        xi = geo.drill[0] - 2 * c
        p, q = 300, 399
        w.tool_start(b["tool"], b["rpm"], f"G0X{fmt(xi)}Z{fmt(c)}")
        w.raw(f"G71U{fmt(b['depth_of_cut'])}R{fmt(b['retract'])}")
        w.raw(
            f"G71P{p}Q{q}U{fmt(-b['finish_allow_x'])}W{fmt(b['finish_allow_z'])}F{fmt(b['feed'])}"
        )
        _profile(w, geo.bores, p, q, xi, b["finish_feed"], external=False)
        w.raw(f"G0X{fmt(xi)}Z{fmt(2 * c)}")
        w.raw(f"G41G0X{fmt(xi)}Z{fmt(c)}")
        w.raw(f"G70P{p}Q{q}")
        w.raw(f"G40G0X{fmt(xi)}Z{fmt(2 * c)}")
        w.tool_end()
        ops.append(_op("bore", b, f"Rough and finish bore profile N{p}-N{q}"))
        _finish_note(geo, "Bore finish", b["finish_feed"], b["tool"])
        _fillet_note(geo, [*geo.bores, *(geo.back.bores if geo.back else [])], b["tool"], "bore")

    inner = [g for g in geo.grooves if g.internal]
    if inner:
        _cut_bore_grooves(w, inner, vals["id_groove"], c, ops, "")
    outer = [g for g in geo.grooves if not g.internal]
    if outer:
        _cut_grooves(w, outer, vals["groove"], xs, c, ops, "")
    if geo.threads:
        _cut_threads(w, geo.threads, vals["thread"], xs, c, ops, "", geo.od, geo.grooves)

    front_fg = [fg for fg in geo.face_grooves if fg.end == "front"]
    if front_fg:
        _cut_face_grooves(w, front_fg, vals["face_groove"], c, ops, "")

    if part_off:
        pv = vals["part"]
        zp = -(geo.length + back_stock) - (pv["width"] if pv["ref_edge"] == "left" else 0.0)
        w.tool_start(pv["tool"], pv["rpm"], f"G0X{fmt(xs)}Z{fmt(c)}")
        w.raw(f"G0Z{fmt(zp)}")
        end_x = (
            geo.part_off_end_x
            if geo.part_off_end_x is not None
            else _part_off_end(geo, geo.length + back_stock)
        )
        _peck_part_off(w, geo.bar, end_x, pv["feed"])
        w.raw(f"G0X{fmt(xs)}")
        w.raw(f"G0Z{fmt(c)}")
        w.tool_end()
        left = f" + {fmt(back_stock)} for facing the back" if back_stock else ""
        ops.append(
            _op(
                "part",
                pv,
                f"Part off at length {fmt(geo.length)}{left}, pecking {fmt(PART_PECK)} mm "
                f"to X{fmt(end_x)}",
            )
        )

    if geo.back:
        # The machine stops (M00) and the comments tell the operator to turn the part around;
        # Cycle Start then runs the second side. Its first N block can still be found by
        # sequence search, to run only the second side (a batch of first sides done before).
        grip = float(g["grip"])
        on_thread = next((t for t in geo.threads if t.z_start > -grip), None)
        w.turn_around(
            part_off=bool(part_off),
            stock=back_stock,
            grip=grip,
            gripped_thread=f"{on_thread.size}X{fmt(on_thread.pitch)}" if on_thread else "",
        )
        ops.append(
            {
                "key": "turn",
                "label": "Turn the part around (operator)",
                "tool_code": None,
                "rpm": None,
                "summary": (
                    "Program stop M00: "
                    + ("take the parted part, remove the bar, " if part_off else "")
                    + f"grip {fmt(float(g['grip']))} mm of the finished front end with the back "
                    "end out (nothing is cut there), touch off the back face as "
                    f"Z{fmt(back_stock)}, then Cycle Start"
                ),
            }
        )
        start_n = w.n + 1
        w.insert(header_end, "(1ST OPN)")
        w.insert(
            header_end,
            f"(AT THE M00 STOP TURN THE PART AROUND. BACK END ONLY - SEARCH N{start_n})",
        )
        _second_clamping(w, geo, vals, xs, c, back_stock, ops)
    w.program_end()
    w.raw("%")
    text = w.text()
    # Last check of the finished program, move by move: the side held in the chuck is never cut.
    clamped = _clamped_side_cuts(text, geo, vals, back_stock, bool(part_off))
    if clamped:
        return Result(None, clamped, [])
    return Result(text, [], ops.with_lines(), list(geo.notes))


INSIDE_OPS = ("drill", "bore", "id_groove")  # tools that work inside the hole, not on the OD


def _clamped_side_cuts(
    text: str,
    geo: Geometry,
    vals: dict[str, dict[str, Any]],
    back_stock: float,
    part_off: bool,
) -> list[str]:
    """Never cut the clamped side. Every move of a tool that works on the outside (turning,
    facing, grooving, threading, parting) must stay out of what the chuck holds:

    - first clamping, from bar: the bar behind the part-off (the part-off blade's far edge);
    - first clamping, cut blank: the grip length at the blank's back end;
    - after turning the part around: the grip length on the finished front end (so no face
      cut and no turning of the clamped side, ever).

    Drills and boring bars work inside the hole, inside the jaws' grip, and are not limited."""
    grip = float(vals["general"]["grip"])
    length = geo.length
    inside = {
        int(v["tool"].tool_code[1:3])
        for key in INSIDE_OPS
        if key in vals and vals[key].get("tool") is not None
        for v in [vals[key]]
        if v["tool"].tool_code[1:3].isdigit()
    }
    if part_off:
        # the blade's far (chuck-side) edge, whichever edge its Z offset is set on
        first_limit = -(length + back_stock) - vals["part"]["width"]
        first_what = "the bar held in the chuck, behind the part-off"
    else:
        first_limit = -(length + back_stock - grip)
        first_what = f"the {fmt(grip)} mm of the blank the jaws hold"
    limits = {1: (first_limit, first_what)}
    if geo.back:
        limits[2] = (
            -(length - grip),
            f"the {fmt(grip)} mm of the finished front end the jaws hold after turning it around",
        )
    out: list[str] = []
    for seg in backplot(text).segments:
        lim = limits.get(seg.op)
        if lim is None or seg.tool is None or seg.tool in inside:
            continue
        z = min(p[0] for p in seg.points)
        if z < lim[0] - 1e-6:
            side = "first clamping" if seg.op == 1 else "after turning the part around"
            msg = (
                f"Line {seg.line}: T{seg.tool:02d} goes to Z{fmt(z)} ({side}), into {lim[1]} "
                f"(beyond Z{fmt(lim[0])}). The clamped side is never cut: shorten the feature "
                "there, turn it in the other clamping, or change the grip length."
            )
            if msg not in out:
                out.append(msg)
    return out[:10]


def _second_clamping(
    w: "_Writer",
    geo: Geometry,
    vals: dict[str, dict[str, Any]],
    xs: float,
    c: float,
    stock: float,
    ops: list[dict[str, Any]],
) -> None:
    """Part turned around: Z0 = finished back face. Same tools and values as the first side.

    It starts from what the first clamping left at this end: the finished OD (or the bar) and
    the finished hole. Where only a chamfer, radius or cone is left to cut (no deeper than one
    roughing cut), the finishing tool cuts it in one pass, as the proven programs do.
    """
    b = geo.back
    assert b is not None
    w.raw("(2ND OPN - PART TURNED AROUND, Z0 = FINISHED BACK FACE)")
    hole = b.drill[0] if b.drill else geo.through_hole()
    turned_full = bool(geo.od) and -geo.od[-1].z_back >= geo.length - 1e-9
    top = geo.od[-1].dia if turned_full else xs - 2 * c  # OD at this end after the 1st side
    xo = top + 2 * c
    if b.drill:
        d = vals["drill"]
        w.tool_start(d["tool"], d["rpm"], f"G0X0.0Z{fmt(c)}")
        w.raw(f"G74R{fmt(d['retract'])}")
        w.raw(f"G74Z{fmt(-b.drill[1])}Q{round(d['peck'] * 1000)}F{fmt(d['feed'])}")
        w.raw(f"G0Z{fmt(c)}")
        w.tool_end()
        ops.append(_op("drill", d, f"2nd side: drill D{fmt(b.drill[0])} to Z{fmt(-b.drill[1])}"))

    r = vals["rough"]
    nose = r["tool"].nose_radius or 0.0
    face_end = hole - 2 * nose if hole is not None else -2 * nose
    if hole is not None and not b.drill and geo.hole_x is not None and geo.hole_x < face_end:
        face_end = geo.hole_x  # the proven program faces to here: inside the hole
    # the back-face stock was never turned: it is still the bar (or blank) size
    xf = max(xo, xs) if stock > 0 else xo
    w.tool_start(r["tool"], r["rpm"], f"G0X{fmt(xf)}Z{fmt(c)}")
    fin_face = "finish" in vals  # the finishing tool faces to length
    zs = _face_passes(stock, FACE_FINISH if fin_face else 0.0, r["depth_of_cut"])
    for z in zs:
        w.raw(f"G0Z{fmt(z)}")
        w.raw(f"G1X{fmt(face_end)}F{fmt(r['feed'])}")
        w.raw(f"G0X{fmt(xf)}Z{fmt(c)}")
    left = f" to Z{fmt(zs[-1])}" if zs and zs[-1] > 0 else ""
    summary = f"2nd side: face {fmt(stock)}{left} in {len(zs)} pass(es)"
    od_light = bool(b.od) and (top - min(_starts(b.od, True))) / 2 <= r["depth_of_cut"] + 1e-9
    if b.od and not od_light:
        p, q = 500, 599
        w.raw(f"G71U{fmt(r['depth_of_cut'])}R{fmt(r['retract'])}")
        w.raw(f"G71P{p}Q{q}U{fmt(r['finish_allow_x'])}W{fmt(r['finish_allow_z'])}F{fmt(r['feed'])}")
        _profile(w, b.od, p, q, xo, vals["finish"]["feed"], external=True)
        w.raw(f"G0X{fmt(xo)}Z{fmt(c)}")
        summary += f"; rough back OD N{p}-N{q}"
    w.tool_end()
    ops.append(_op("rough", r, summary))
    if fin_face or b.od:
        fin = vals["finish"]
        w.tool_start(fin["tool"], fin["rpm"], f"G0X{fmt(xf)}Z{fmt(2 * c)}")
        what = "2nd side: "
        if fin_face:
            fe = _finish_face(w, fin, hole, face_end, xf, c)
            what += f"finish face to length (Z0.0 to X{fmt(fe)})"
        if b.od:
            if fin_face and abs(xo - xf) > 1e-9:  # _finish_face ends at X xf
                w.raw(f"G0X{fmt(xo)}Z{fmt(2 * c)}")
            w.raw(f"G42G0X{fmt(xo)}Z{fmt(c)}")
            if od_light:
                _profile(w, b.od, 500, 599, xo, fin["feed"], external=True)
            else:
                w.raw("G70P500Q599")
            w.raw(f"G40G0X{fmt(xo)}Z{fmt(2 * c)}")
            how = "in one pass (only the corner is left)" if od_light else "N500-N599"
            what += ("; " if fin_face else "") + f"finish back OD {how}"
        w.tool_end()
        ops.append(_op("finish", fin, what))

    if b.bores and hole is not None:
        bv = vals["bore"]
        xi = hole - 2 * min(c, 1.0)  # inside the finished hole
        light = (max(_starts(b.bores, False)) - hole) / 2 <= bv["depth_of_cut"] + 1e-9
        p, q = 700, 799
        w.tool_start(bv["tool"], bv["rpm"], f"G0X{fmt(xi)}Z{fmt(2 * c if light else c)}")
        if light:
            w.raw(f"G41G0X{fmt(xi)}Z{fmt(c)}")
            _profile(w, b.bores, p, q, xi, bv["finish_feed"], external=False)
        else:
            w.raw(f"G71U{fmt(bv['depth_of_cut'])}R{fmt(bv['retract'])}")
            w.raw(
                f"G71P{p}Q{q}U{fmt(-bv['finish_allow_x'])}W{fmt(bv['finish_allow_z'])}"
                f"F{fmt(bv['feed'])}"
            )
            _profile(w, b.bores, p, q, xi, bv["finish_feed"], external=False)
            w.raw(f"G0X{fmt(xi)}Z{fmt(2 * c)}")
            w.raw(f"G41G0X{fmt(xi)}Z{fmt(c)}")
            w.raw(f"G70P{p}Q{q}")
        w.raw(f"G40G0X{fmt(xi)}Z{fmt(2 * c)}")
        w.tool_end()
        how = (
            "finish in one pass (only the corner is left)"
            if light
            else f"rough and finish N{p}-N{q}"
        )
        ops.append(_op("bore", bv, f"2nd side: back bore, {how}"))

    inner = [g for g in b.grooves if g.internal]
    if inner:
        _cut_bore_grooves(w, inner, vals["id_groove"], c, ops, "2nd side: ")
    outer = [g for g in b.grooves if not g.internal]
    if outer:
        _cut_grooves(w, outer, vals["groove"], xo, c, ops, "2nd side: ")
    if b.threads:
        _cut_threads(w, b.threads, vals["thread"], xo, c, ops, "2nd side: ", b.od, b.grooves)

    back_fg = [fg for fg in geo.face_grooves if fg.end == "back"]
    if back_fg:
        _cut_face_grooves(w, back_fg, vals["face_groove"], c, ops, "2nd side: ")


def _cut_grooves(
    w: "_Writer",
    grooves: list[Groove],
    gv: dict[str, Any],
    xs: float,
    c: float,
    ops: list[dict[str, Any]],
    side: str,
) -> None:
    w.tool_start(gv["tool"], gv["rpm"], f"G0X{fmt(xs)}Z{fmt(c)}")
    for gr in grooves:
        _groove(w, gr, gv, xs, gr.entry + 1.0, sign=1)  # 0.5 a side over the OD it is in
    w.raw(f"G0Z{fmt(c)}")
    w.tool_end()
    ops.append(_op("groove", gv, f"{side}{len(grooves)} groove(s), roughed then finished to size"))


def _cut_bore_grooves(
    w: "_Writer",
    grooves: list[Groove],
    iv: dict[str, Any],
    c: float,
    ops: list[dict[str, Any]],
    side: str,
) -> None:
    """Internal grooving bar: in along the bore 0.5 mm a side inside the smallest hole on the
    way, plunge outwards (+X) to the groove diameter, back to the bore, then out along Z."""

    def xi(g: Groove) -> float:
        return g.entry - 1.0

    w.tool_start(iv["tool"], iv["rpm"], f"G0X{fmt(xi(grooves[0]))}Z{fmt(c)}")
    for k, gr in enumerate(grooves):
        x = xi(gr)
        if k:
            w.raw(f"G0X{fmt(x)}")
        _groove(w, gr, iv, x, x, sign=-1)
        w.raw(f"G0Z{fmt(c)}")
    w.tool_end()
    what = "; ".join(f"Ø{fmt(g.dia)} x {fmt(g.width)} at {fmt(g.position)}" for g in grooves)
    ops.append(_op("id_groove", iv, f"{side}bore groove {what}"))


def _cut_threads(
    w: "_Writer",
    threads: list[Thread],
    tv: dict[str, Any],
    xs: float,
    c: float,
    ops: list[dict[str, Any]],
    side: str,
    od: list[Step] | None = None,
    grooves: list[Groove] | None = None,
) -> None:
    w.tool_start(tv["tool"], tv["rpm"], f"G0X{fmt(xs)}Z{fmt(c)}")
    done: list[str] = []
    for t in threads:
        pull = _thread_pull_out(t, od or [], grooves or [])
        h = round(0.61343 * t.pitch, 3)  # ISO 68-1 external thread depth
        # cut deeper than the basic profile by es + half of Td2, so the pitch diameter lands in
        # the middle of the class's band (at the basic depth a 6g thread is above its maximum:
        # the GO ring gauge does not go on)
        es, _, td2 = iso_external(t.major, t.pitch, t.cls)
        minor = round(t.major - 2 * h + es - td2 / 2, 3)
        d2 = t.major - 0.649519 * t.pitch + es - td2 / 2
        odn = f", OD turned to {fmt(t.turned)}" if t.turned is not None else ""
        assumed = "" if t.cls_given else ", class not on the drawing: 6g assumed"
        done.append(
            f"{t.size}x{fmt(t.pitch)}-{t.cls} (pitch dia {d2:.3f} +/-{td2 / 2:.3f}{odn}{assumed})"
        )
        lead = _thread_lead_in(tv["rpm"], t.pitch, c)
        w.raw(f"G0X{fmt(t.major + 2 * c)}Z{fmt(t.z_start + lead)}")
        # P mm rr aa: finishing passes, pull-out chamfer (0.1 x lead), 60 deg insert. With no
        # relief groove the tool pulls out along the thread over `pull` leads after the full
        # length, so the thread runs out like a die-cut one instead of stopping in a step.
        w.raw(
            f"G76P{int(tv['finish_passes']):02d}{pull:02d}60Q{round(tv['min_depth'] * 1000)}"
            f"R{fmt(tv['finish_allowance'])}"
        )
        z_end = t.z_start - t.length - pull * t.pitch / 10
        w.raw(
            f"G76X{fmt(minor)}Z{fmt(round(z_end, 3))}P{round(h * 1000)}"
            f"Q{round(tv['first_depth'] * 1000)}F{fmt(t.pitch)}"
        )
    w.raw(f"G0X{fmt(xs)}Z{fmt(c)}")
    w.tool_end()
    ops.append(_op("thread", tv, side + ", ".join(done)))


def _thread_pull_out(t: Thread, od: list[Step], grooves: list[Groove]) -> int:
    """Pull-out chamfer for G76 in 0.1 x lead (0 = straight out). None when a relief groove
    starts at the thread end (the tool runs into it). Else one lead, less when the next
    shoulder (or its fillet) is closer than a lead and a half past the thread end, so the
    insert never touches it."""
    end = t.z_start - t.length
    for g in grooves:
        if not g.internal and -g.position <= end + 1e-6 and -g.position >= end - t.pitch:
            return 0
    host = next((s for s in od if s.z_front >= end - 1e-6 >= s.z_back - 1e-6), None)
    if host is None:
        return 0
    room = end - host.z_back - (host.fillet or 0.0)  # mm from the thread end to the shoulder
    if room >= 1.5 * t.pitch - 1e-9:
        return 10
    return max(0, min(10, int((room - 0.5 * t.pitch) / t.pitch * 10 + 1e-9)))


def _cut_face_grooves(
    w: "_Writer",
    grooves: list["FaceGroove"],
    fv: dict[str, Any],
    c: float,
    ops: list[dict[str, Any]],
    side: str,
) -> None:
    """G74 face grooving: peck along Z to the groove depth, stepping across the groove width.
    X is the blade edge the offset is set on; the blade covers `width` towards the other wall."""
    width = float(fv["width"])
    feed = float(fv["feed"])
    dwell = DWELL_REVS * 60 / float(fv["rpm"])
    gf = GROOVE_FINISH
    above = min(c, 0.5)  # Z the finishing pass is fed in from (the face is finished at Z0)

    def rough_x(fg: "FaceGroove") -> tuple[float, float]:
        first, last = _fg_x(fg, width, fv)
        wall = gf if (first - last) / 2 >= 2 * gf - 1e-9 else 0.0
        return first - 2 * wall, last + 2 * wall

    w.tool_start(fv["tool"], fv["rpm"], f"G0X{fmt(rough_x(grooves[0])[0])}Z{fmt(c)}")
    for k, fg in enumerate(grooves):
        x_first, x_last = _fg_x(fg, width, fv)  # outer wall first, then inner wall
        x_start, x_end = rough_x(fg)
        if k:  # the first groove's start is the tool's approach
            w.raw(f"G0X{fmt(x_start)}Z{fmt(c)}")
        # rough: G74 pecks leaving GROOVE_FINISH on the walls and the bottom
        w.raw(f"G74R{fmt(fv['retract'])}")
        span = (x_start - x_end) / 2  # radial distance the blade moves across
        z_rough = -(fg.depth - gf)
        if span > 1e-9:
            n = max(1, math.ceil(span / (0.8 * width) - 1e-9))
            step = span / n  # radial shift per plunge, at most 80 % of the blade
            w.raw(
                f"G74X{fmt(x_end)}Z{fmt(z_rough)}P{round(step * 1000)}"
                f"Q{round(fv['peck'] * 1000)}F{fmt(feed)}"
            )
        else:
            w.raw(f"G74Z{fmt(z_rough)}Q{round(fv['peck'] * 1000)}F{fmt(feed)}")
        # finish: down the outer wall, dwell, across the bottom to the inner wall, dwell, out
        w.raw(f"G0Z{fmt(c)}")
        w.raw(f"G0X{fmt(x_first)}")
        w.raw(f"G0Z{fmt(above)}")
        w.raw(f"G1Z{fmt(-fg.depth)}F{fmt(feed)}")
        w.raw(f"G4X{fmt(dwell)}")
        if abs(x_first - x_last) > 1e-9:
            w.raw(f"G1X{fmt(x_last)}")
            w.raw(f"G4X{fmt(dwell)}")
        w.raw(f"G1Z{fmt(above)}")
        w.raw(f"G0Z{fmt(c)}")
    w.tool_end()
    what = "; ".join(
        f"Ø{fmt(fg.outer)}/Ø{fmt(fg.inner)} x {fmt(fg.depth)} deep, roughed then finished to size"
        for fg in grooves
    )
    ops.append(_op("face_groove", fv, f"{side}face groove {what}"))


def _fg_x(fg: "FaceGroove", width: float, fv: dict[str, Any]) -> tuple[float, float]:
    """X of the offset edge for the first (outer wall) and last (inner wall) plunge."""
    if fv["ref_edge"] == "outer":
        return fg.outer, fg.inner + 2 * width
    return fg.outer - 2 * width, fg.inner


def _starts(steps: list[Step], external: bool) -> list[float]:
    """Every diameter the profile reaches, corners included."""
    sign = 1 if external else -1
    out: list[float] = []
    for s in steps:
        out += [s.dia, s.d0]
        if s.fillet:
            out.append(s.dia + sign * 2 * s.fillet)
        if s.corner.chamfer:
            out.append(s.d0 - sign * 2 * s.corner.chamfer[1])
        if s.corner.radius:
            out.append(s.d0 - sign * 2 * s.corner.radius)
        if s.corner.cone:
            out.append(s.corner.cone[0])
    return out


def _op(key: str, v: dict[str, Any], summary: str) -> dict[str, Any]:
    tool: ToolInfo | None = v.get("tool")
    return {
        "key": key,
        "label": OP_BY_KEY[key].label,
        "tool_code": tool.tool_code if tool else None,
        "rpm": v.get("rpm"),
        "summary": summary,
    }


FACE_FINISH = 0.2  # left on a face by the roughing tool; the finishing tool faces to size
GROOVE_FINISH = 0.1  # left on each groove wall and the bottom (a side) for the finishing pass
DWELL_REVS = 1.5  # dwell at a groove bottom: spindle turns, so the bottom is round
RA_LIMIT = 3.2  # finishing note above this theoretical Ra (um)
CORNER_FEED = 2 / 3  # finishing feed factor on chamfers, radii and cones (0.15 -> 0.1)


def _face_passes(stock: float, rest: float, doc: float) -> list[float]:
    """Z of each roughing facing pass, from the stock down to `rest` (the finishing stock)."""
    if stock <= rest + 1e-9:
        return [] if rest > 0 else [0.0]
    n = max(1, math.ceil((stock - rest) / doc - 1e-9))
    return [stock - (i + 1) * (stock - rest) / n for i in range(n)]


def _finish_face(
    w: "_Writer",
    fin: dict[str, Any],
    hole: float | None,
    rough_end: float,
    x_out: float,
    c: float,
) -> float:
    """The finishing tool faces Z0 (holds the length) and backs off in Z before going out, so it
    never drags across the finished face. Returns the X it faces to."""
    nose = fin["tool"].nose_radius
    if nose is None:
        end = rough_end
    else:
        end = hole - 2 * nose if hole is not None else -2 * nose
        if hole is not None:
            end = min(end, max(rough_end, hole - 2 * c))  # inside the hole, past the edge
    w.raw("G0Z0.0")
    w.raw(f"G1X{fmt(end)}F{fmt(fin['feed'])}")
    w.raw(f"G0Z{fmt(c)}")
    w.raw(f"G0X{fmt(x_out)}Z{fmt(2 * c)}")
    return end


def _fillet_note(geo: Geometry, steps: list[Step], tool: ToolInfo, what: str) -> None:
    """The insert's nose cannot cut an inside radius smaller than itself."""
    nose = tool.nose_radius
    for s in steps:
        if s.fillet and nose and s.fillet < nose - 1e-9:
            geo.notes.append(
                f"Fillet R{fmt(s.fillet)} at the end of {what} {fmt(s.dia)}: the R{fmt(nose)} nose "
                f"of {tool.tool_code} leaves R{fmt(nose)}. Use a smaller nose for this corner."
            )


def _finish_note(geo: Geometry, what: str, feed: float, tool: ToolInfo) -> None:
    """Theoretical roughness Ra = f^2 / (32 r) (um, f mm/rev, r mm) for the finishing pass."""
    r = tool.nose_radius
    if not r:
        return
    ra = feed * feed / (32 * r) * 1000
    if ra > RA_LIMIT + 1e-9:
        f32 = math.floor(math.sqrt(3.2 * 32 * r / 1000) * 1000) / 1000
        f16 = math.floor(math.sqrt(1.6 * 32 * r / 1000) * 1000) / 1000
        geo.notes.append(
            f"{what}: F{fmt(feed)} with the R{fmt(r)} nose of {tool.tool_code} gives about "
            f"Ra {ra:.1f} um (theory, f^2/32r). For Ra 3.2 use F{fmt(f32)} or less, for Ra 1.6 "
            f"F{fmt(f16)}. Check the drawing's surface finish."
        )


def _groove(
    w: "_Writer", gr: Groove, v: dict[str, Any], x_out: float, x_back: float, sign: int
) -> None:
    """One groove to size: rough plunges leaving GROOVE_FINISH on the walls and the bottom, then
    one finishing pass down the back wall, along the bottom and up the front wall, with a dwell
    in each bottom corner. sign = 1 outside (plunge to -X), -1 in a bore (plunge to +X)."""
    insert = float(v["width"])
    feed = float(v["feed"])
    ref = v["ref_edge"]
    dwell = DWELL_REVS * 60 / float(v["rpm"])
    z_front = -gr.position
    wall = GROOVE_FINISH if gr.width - insert >= 2 * GROOVE_FINISH - 1e-9 else 0.0
    x_rough = gr.dia + sign * 2 * GROOVE_FINISH
    sized = _plunges(z_front, gr.width, insert, ref)
    # a groove the insert's own width: one plunge to size, nothing to rough separately
    rough = [] if len(sized) == 1 else _plunges(z_front - wall, gr.width - 2 * wall, insert, ref)
    for k, z in enumerate(rough):
        w.raw(f"G0Z{fmt(z)}")
        if k == 0 and abs(x_out - x_back) > 1e-9:
            w.raw(f"G0X{fmt(x_back)}")
        w.raw(f"G1X{fmt(x_rough)}F{fmt(feed)}")
        w.raw(f"G0X{fmt(x_back)}")
    first, last = sized[0], sized[-1]  # offset edge on the front wall / on the back wall
    # rapid only to where the roughing left the tool clear; feed the last GROOVE_FINISH into the
    # back wall (it may be a finished shoulder face) and down it
    start = rough[-1] if rough else last
    if not rough:  # (after roughing the tool is already there)
        w.raw(f"G0Z{fmt(start)}")
    if not rough and abs(x_out - x_back) > 1e-9:
        w.raw(f"G0X{fmt(x_back)}")
    if abs(start - last) > 1e-9:
        w.raw(f"G1Z{fmt(last)}F{fmt(feed)}")
        w.raw(f"X{fmt(gr.dia)}")
    else:
        w.raw(f"G1X{fmt(gr.dia)}F{fmt(feed)}")
    w.raw(f"G4X{fmt(dwell)}")
    if abs(last - first) > 1e-9:
        w.raw(f"G1Z{fmt(first)}")
        w.raw(f"G4X{fmt(dwell)}")
    w.raw(f"G1X{fmt(x_back)}")
    if abs(x_out - x_back) > 1e-9:
        w.raw(f"G0X{fmt(x_out)}")


PART_PECK = 2.0  # part-off: X step (on the diameter) between chip breaks, as O0001-O0003
PART_BACK = 0.5  # and the back-off after each step
PART_INSIDE = 2.0  # stop this far (on the diameter) inside the hole the part-off reaches
DRILL_POINT = 0.3  # 118 deg drill point length / drill diameter


def _part_off_end(geo: Geometry, z_cut: float) -> float:
    """X where the part-off blade has cut the part free: a little inside the hole at the
    part's (unfaced) back face, or the centre for a solid part."""
    hole = 0.0
    if geo.bores and -geo.bores[-1].z_back >= z_cut - 1e-9:
        hole = geo.bores[-1].dia
    if geo.drill:
        dia, tip = geo.drill
        full = tip - DRILL_POINT * dia  # the drill's depth is programmed to its tip
        if z_cut <= full + 1e-9:
            hole = max(hole, dia)
        elif z_cut < tip:
            hole = max(hole, dia * (tip - z_cut) / (DRILL_POINT * dia))
    end = hole - PART_INSIDE
    return round(end, 1) if end >= 2.0 else 0.0


def _peck_part_off(w: "_Writer", bar: float, end_x: float, feed: float) -> None:
    """Plunge from the bar to end_x in PART_PECK steps, backing off PART_BACK after each step to
    break the chip (the proven part-offs on this machine)."""
    xs: list[float] = []
    x = bar
    while x - PART_PECK > end_x + 1e-9:
        x -= PART_PECK
        xs.append(x)
    xs.append(end_x)
    for i, x in enumerate(xs):
        if i == len(xs) - 1:  # the part breaks free: half feed, no burr or ring torn off
            w.raw(f"X{fmt(x)}F{fmt(max(round(feed / 2, 3), 0.005))}")
        else:
            w.raw(f"G1X{fmt(x)}F{fmt(feed)}" if i == 0 else f"X{fmt(x)}")
            w.raw(f"X{fmt(x + PART_BACK)}")


def _thread_lead_in(rpm: float, pitch: float, c: float) -> float:
    """Start distance before the thread: the Z axis must reach the pitch speed first (FANUC
    rule of thumb delta1 = S x P / 1800 x 3.605), and at least 3 pitches."""
    need = max(c, 3 * pitch, rpm * pitch / 1800 * 3.605)
    return math.ceil(need * 2 - 1e-9) / 2  # to 0.5 mm


def _plunges(z_front: float, width: float, insert: float, ref: str) -> list[float]:
    """Z positions of the insert's offset edge for each plunge, front first."""
    n = max(1, math.ceil(width / insert - 1e-9))
    first_right = z_front
    last_right = z_front - width + insert
    rights = (
        [first_right]
        if n == 1
        else [first_right + (last_right - first_right) * k / (n - 1) for k in range(n)]
    )
    return [e - insert if ref == "left" else e for e in rights]


def _profile(
    w: "_Writer",
    steps: list[Step],
    p: int,
    q: int,
    x_exit: float,
    feed: float,
    *,
    external: bool,
) -> None:
    """Finished contour between N p and N q (G71 type I: first block moves X only)."""
    sign = 1 if external else -1  # corners cut in from the outside (OD) or the inside (bore)
    arc = "G3" if external else "G2"  # a convex corner; a fillet (concave) turns the other way
    root_arc = "G2" if external else "G3"

    def corner_start(s: Step) -> float:
        return _corner_start(s, external)

    # Chamfers, radii and cones are finished at CORNER_FEED x the feed (as the proven 3227C07701
    # program: F0.1 on the corners, F0.15 on the straights): the edge comes out clean and sharp.
    # G71 ignores F in the P-Q blocks while roughing; G70 uses them.
    slow_f = round(feed * CORNER_FEED, 3)
    slow = False

    def mv(line: str, corner: bool = False) -> None:
        nonlocal slow
        if corner != slow:
            line += f"F{fmt(slow_f if corner else feed)}"
            slow = corner
        w.raw(line)

    w.raw(f"N{p}G0X{fmt(corner_start(steps[0]))}")
    w.raw(f"G1Z{fmt(steps[0].z_front)}F{fmt(feed)}")
    for i, s in enumerate(steps):
        if i:
            mv(f"G1X{fmt(corner_start(s))}")  # the shoulder (from the fillet's end if any)
        if s.corner.chamfer:
            z = s.z_front - s.corner.chamfer[0]
            mv(f"G1X{fmt(s.dia_at(z))}Z{fmt(z)}", corner=True)
        elif s.corner.radius:
            r = s.corner.radius
            mv(f"{arc}X{fmt(s.dia_at(s.z_front - r))}Z{fmt(s.z_front - r)}R{fmt(r)}", corner=True)
        elif s.corner.cone:
            x1, z1, x2, z2 = s.corner.cone_points(s.d0, s.z_front)
            blend = s.corner.cone[2]
            if blend > 0:
                mv(f"G1X{fmt(x1)}Z{fmt(z1)}", corner=True)
                mv(f"{arc}X{fmt(x2)}Z{fmt(z2)}R{fmt(blend)}", corner=True)
            else:
                mv(f"G1X{fmt(x2)}Z{fmt(z2)}", corner=True)
        if s.front is None and s.fillet:
            r = s.fillet
            mv(f"G1Z{fmt(s.z_back + r)}")
            mv(f"{root_arc}X{fmt(s.dia + sign * 2 * r)}Z{fmt(s.z_back)}R{fmt(r)}", corner=True)
        elif s.front is None:
            mv(f"G1Z{fmt(s.z_back)}")
        else:  # taper: one straight line to the end diameter
            mv(f"G1X{fmt(s.dia)}Z{fmt(s.z_back)}")
    mv(f"N{q}G1X{fmt(x_exit)}")


APPROACH_Z = 10.0  # every tool comes in at this Z before going to the clearance


class _OpLog(list[dict[str, Any]]):
    """The operations, each marked with the program line where its tool block starts (or the
    operator's stop), so the screen can show the program step by step: every operation with
    exactly the lines that make it, up to where the next one starts."""

    def __init__(self, w: "_Writer") -> None:
        super().__init__()
        self.w = w
        w.oplog = self

    def append(self, op: dict[str, Any]) -> None:
        start = self.w.marks[-1] if self.w.marks else len(self.w.lines)
        super().append({**op, "_start": start})

    def with_lines(self) -> list[dict[str, Any]]:
        """The operations with first_line / last_line (1-based, in the final text). The header
        and the program end (M30, %) belong to no operation."""
        out = []
        for k, op in enumerate(self):
            end = self[k + 1]["_start"] if k + 1 < len(self) else len(self.w.lines) - 2
            out.append(
                {key: v for key, v in op.items() if key != "_start"}
                | {"first_line": op["_start"] + 1, "last_line": max(op["_start"] + 1, end)}
            )
        return out


class _Writer:
    def __init__(self, clearance: float, spindle: str) -> None:
        self.lines: list[str] = []
        self.n = 0
        self.c = clearance
        self.spindle = spindle
        self.oplog: list[dict[str, Any]] = []  # the operations, marked where each one starts
        self.marks: list[int] = []  # where each tool block (or operator stop) starts

    def raw(self, line: str) -> None:
        self.lines.append(line)

    def tool_start(self, tool: ToolInfo, rpm: int, approach: str) -> None:
        """Tool change at home, then in to the start X at APPROACH_Z and only then to the
        clearance in Z (G0X..Z10.0 / Z2.0, as every proven program)."""
        self.n += 1
        self.marks.append(len(self.lines))
        label = _comment(tool.description) or tool.tool_type.upper().replace("_", " ")
        self.raw(f"N{self.n}({label})")
        self.raw("G28U0W0")
        self.raw(f"G97S{int(rpm)}{self.spindle}")
        self.raw(tool.tool_code)
        m = re.fullmatch(r"G0X(-?[\d.]+)Z(-?[\d.]+)", approach)
        if m and float(m.group(2)) < APPROACH_Z:
            self.raw(f"G0X{m.group(1)}Z{fmt(APPROACH_Z)}M8")
            self.raw(f"G0Z{m.group(2)}")
        else:
            self.raw(f"{approach}M8")

    def tool_end(self) -> None:
        self.raw("G28U0W0")
        self.raw("M01")

    def insert(self, index: int, line: str) -> None:
        """Insert a line before `index` (the header); the operations' line marks move with it."""
        self.lines.insert(index, line)
        for op in self.oplog:
            if op["_start"] >= index:
                op["_start"] += 1
        self.marks = [m + 1 if m >= index else m for m in self.marks]

    def _stop(self) -> None:
        """Coolant off, home with the spindle stopping (M09 / G28U0W0M05)."""
        if self.lines[-2:] == ["G28U0W0", "M01"]:
            del self.lines[-2:]
        self.raw("M09")
        self.raw("G28U0W0M05")

    def program_end(self) -> None:
        """Coolant off, home with the spindle stopping, end (M09 / G28U0W0M05 / M30)."""
        self._stop()
        self.raw("M30")

    def turn_around(
        self, *, part_off: bool, stock: float, grip: float, gripped_thread: str = ""
    ) -> None:
        """Program stop for the operator to turn the part around (second clamping). The spindle
        and coolant are off and the turret is home; the comments are the instructions shown on
        the control's program screen at the stop."""
        self._stop()
        self.marks.append(len(self.lines))
        self.raw("(OPERATOR - TURN THE PART AROUND)")
        if part_off:
            self.raw("(1. TAKE THE PARTED PART, REMOVE THE BAR)")
        else:
            self.raw("(1. OPEN THE CHUCK, TAKE THE PART OUT)")
        self.raw(f"(2. GRIP {fmt(grip)} MM OF THE FINISHED FRONT END, BACK END OUT)")
        if gripped_thread:
            self.raw(f"(   THE GRIP IS ON THE {gripped_thread} THREAD - USE A SPLIT THREADED)")
            self.raw("(   BUSH OR SOFT JAWS, NEVER HARD JAWS ON THE THREAD)")
        self.raw(f"(3. TOUCH OFF THE BACK FACE AS Z{fmt(stock)})")
        self.raw("(4. CLOSE THE DOOR, PRESS CYCLE START)")
        self.raw("M00(TURN PART AROUND)")

    def text(self) -> str:
        return "\n".join(self.lines) + "\n"
