"""Two-agent AI drawing reader (Claude).

Agent 1 (Extractor) reads the drawing as an image into the feature table. Agent 2 (Verifier)
checks every value against the drawing and corrects it; if it found mistakes, or the two readers'
callout inventories do not agree, it looks once more (at most two verification rounds).

Precision: every page goes as the PDF plus a whole-sheet image and zoomed tiles at the model's
full resolution (drawing_images), so small tolerances are read, not guessed.
Completeness: both agents list every callout on the drawing (with inspection balloon numbers)
and where it went in the table. Code compares the two inventories, the balloon numbers 1..N and
the numbers in the PDF's text layer; anything not accounted for is sent back for a second look,
and whatever is still open is listed for the engineer to check on the drawing.

Only values the last Verifier round accepted or corrected become suggestions ("ai" cells).
"value"/"confirmed" are never set: an engineer ticks every value (safety rule 3).

Off unless MANUFAI_AI_READER=claude and an Anthropic credential (ANTHROPIC_API_KEY) is set.
"""

import asyncio
import base64
import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any

from app.ai.drawing_images import DrawingImages, render
from app.ai.drawing_reader import DrawingReader, DrawingReaderError, Progress, ReaderResult
from app.ai.prompts import (
    EXTRACTION_SCHEMA,
    VERIFICATION_SCHEMA,
    VERIFIER_SYSTEM,
    extractor_system,
)
from app.ai.solid import parse_solid, solid_gaps
from app.services.feature_tables import FEATURE_TYPES, HEADER_FIELDS, Kind, TableData

log = logging.getLogger(__name__)

MAX_VERIFY_ROUNDS = 2
# The most the model can answer (thinking included). A careful read of a dense sheet thinks long:
# at effort "max" agent 1 used all of 64,000 tokens on thinking and wrote no answer.
MAX_TOKENS = 128000
# List prices, US$ per million tokens (for the cost shown to the engineer).
PRICES = {
    "claude-opus-5-5": {"input": 4.0, "output": 20.0, "cache_write": 5.0, "cache_read": 0.20},
    "claude-sonnet-5-5": {"input": 2.0, "output": 10.0, "cache_write": 2.5, "cache_read": 0.10},
}
PRICE = PRICES["claude-opus-5-5"]
# When an answer is still cut off, try once more one effort level lower.
LOWER_EFFORT = {"max": "xhigh", "xhigh": "high", "high": "medium"}
LOW_CONFIDENCE = 0.7
FALLBACK_BETA = "server-side-fallback-2026-07-01"
_KEEP = {"ok", "wrong"}  # the verifier accepted the value, or supplied the correction
_PATH = re.compile(r"^(?:header\.(\w+)|features\[(\d+)\]\.fields\.(\w+))$")


def media_type(content: bytes) -> str | None:
    if content.startswith(b"%PDF-"):
        return "application/pdf"
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp"
    return None


def drawing_block(content: bytes) -> dict[str, Any]:
    """The drawing as a document (PDF pages are read as images) or an image block."""
    mtype = media_type(content)
    if mtype is None:
        raise DrawingReaderError("The drawing must be a PDF or an image (PNG, JPG or WEBP).")
    data = base64.standard_b64encode(content).decode("ascii")
    kind = "document" if mtype == "application/pdf" else "image"
    return {"type": kind, "source": {"type": "base64", "media_type": mtype, "data": data}}


_REGAIN = re.compile(r"regain access on ([0-9-]+ at [0-9:]+ UTC)", re.I)


def usage_limit_message(text: str) -> str | None:
    """A plain message when the Anthropic workspace has reached its spending limit, else None."""
    if "usage limit" not in text.lower():
        return None
    when = _REGAIN.search(text)
    return (
        "The Anthropic workspace of this API key has reached its usage limit"
        + (f" (access returns on {when.group(1)})" if when else "")
        + ". Raise the limit in the Anthropic Console (Settings > Limits) or wait, then read "
        "the drawing again. Nothing was charged for this attempt."
    )


class AnswerCutOff(DrawingReaderError):
    """The model used all its answer room (usually thinking) before writing the answer."""


class ClaudeDrawingReader(DrawingReader):
    def __init__(
        self,
        model: str,
        effort: str = "high",
        client: Any = None,
        tiles: bool = True,
        api_key: str | None = None,
    ) -> None:
        self.model = model
        self.effort = effort
        self.tiles = tiles
        if client is None:
            import anthropic  # optional dependency: pip install "manufai-server[ai]"

            # the key from the settings (.env), else the SDK's own lookup (environment)
            client = anthropic.Anthropic(api_key=api_key) if api_key else anthropic.Anthropic()
        self.client = client

    # ------------------------------------------------------------------ calls

    # True for readers that must run inside the caller's event loop (the in-browser server).
    runs_in_event_loop = False

    def _request(
        self, system: str, content: list[dict[str, Any]], schema: dict[str, Any]
    ) -> dict[str, Any]:
        """The Messages API request (both agents): adaptive thinking, structured JSON output, and
        server-side fallback if the model declines."""
        return {
            "model": self.model,
            "max_tokens": MAX_TOKENS,
            "fallbacks": "default",
            "thinking": {"type": "adaptive"},
            "output_config": {
                "effort": self.effort,
                "format": {"type": "json_schema", "schema": schema},
            },
            "system": system,
            "messages": [{"role": "user", "content": content}],
        }

    @staticmethod
    def _answer(stop_reason: str | None, text: str) -> dict[str, Any]:
        if stop_reason == "refusal":
            raise DrawingReaderError(
                "The AI declined to read this drawing. Enter the values by hand."
            )
        if stop_reason == "max_tokens":
            raise AnswerCutOff("The AI answer was cut off. Enter the values by hand.")
        try:
            answer = json.loads(text)
        except json.JSONDecodeError as e:
            raise DrawingReaderError("The AI answer was not valid JSON.") from e
        if not isinstance(answer, dict):
            raise DrawingReaderError("The AI answer was not a JSON object.")
        return answer

    def _count(self, usage: Any) -> None:
        """Add one call's tokens to this read's total (shown to the engineer with the cost)."""
        if not hasattr(self, "usage"):
            self.usage = {"calls": 0, "input": 0, "output": 0, "cache_write": 0, "cache_read": 0}

        def get(key: str) -> Any:
            return usage.get(key) if isinstance(usage, dict) else getattr(usage, key, None)

        self.usage["calls"] += 1
        for key, field_name in (
            ("input", "input_tokens"),
            ("output", "output_tokens"),
            ("cache_write", "cache_creation_input_tokens"),
            ("cache_read", "cache_read_input_tokens"),
        ):
            v = get(field_name)
            self.usage[key] += int(v) if isinstance(v, int | float) else 0

    def _ask(
        self, system: str, content: list[dict[str, Any]], schema: dict[str, Any]
    ) -> dict[str, Any]:
        with self.client.beta.messages.stream(
            betas=[FALLBACK_BETA], **self._request(system, content, schema)
        ) as stream:
            msg = stream.get_final_message()
        self._count(getattr(msg, "usage", None) or {})
        text = next((b.text for b in msg.content if b.type == "text"), "")
        return self._answer(msg.stop_reason, text)

    async def _aask(
        self, system: str, content: list[dict[str, Any]], schema: dict[str, Any]
    ) -> dict[str, Any]:
        """One agent call. The server reader blocks (it already runs in a worker thread); the
        in-browser reader overrides this with a non-blocking fetch."""
        return self._ask(system, content, schema)

    async def _images(self, file: bytes) -> DrawingImages:
        """Whole-sheet view and zoomed tiles of the drawing (see drawing_images)."""
        return render(file) if self.tiles else DrawingImages()

    async def _agent(
        self, system: str, content: list[dict[str, Any]], schema: dict[str, Any]
    ) -> dict[str, Any]:
        """One agent's answer; if it is cut off, once more one effort level lower."""
        try:
            return await self._aask(system, content, schema)
        except AnswerCutOff:
            lower = LOWER_EFFORT.get(self.effort)
            if lower is None:
                raise
            log.warning("AI answer cut off at effort %s: trying %s", self.effort, lower)
            saved, self.effort = self.effort, lower
            try:
                return await self._aask(system, content, schema)
            finally:
                self.effort = saved

    async def aextract(self, drawing: list[dict[str, Any]], part_number: str) -> dict[str, Any]:
        hint = _part_hint(part_number)
        answer = await self._agent(
            extractor_system(),
            [
                *drawing,
                {"type": "text", "text": f"Read this drawing into the feature table. {hint}"},
            ],
            EXTRACTION_SCHEMA,
        )
        answer["contour"] = parse_contour(answer.get("contour"))
        _parse_shape(answer)
        return answer

    async def averify(
        self,
        drawing: list[dict[str, Any]],
        claim: dict[str, Any],
        gaps: str = "",
        part_number: str = "",
    ) -> dict[str, Any]:
        text = "The first reader's JSON for the attached drawing (a claim to test):\n" + json.dumps(
            claim, ensure_ascii=False
        )
        if hint := _part_hint(part_number):
            text = hint + "\n\n" + text
        if gaps:
            text += "\n\n" + gaps
        answer = await self._agent(
            VERIFIER_SYSTEM, [*drawing, {"type": "text", "text": text}], VERIFICATION_SCHEMA
        )
        answer["corrected"] = corrected_table(answer.get("corrected"))
        answer["corrected"]["contour"] = parse_contour(answer["corrected"].get("contour"))
        _parse_shape(answer["corrected"])
        return answer

    # ------------------------------------------------------------------ pipeline

    def read_report(
        self,
        file: bytes,
        filename: str = "",
        part_number: str = "",
        progress: Progress | None = None,
    ) -> ReaderResult:
        return asyncio.run(self.aread_report(file, filename, part_number, progress))

    async def aread_report(
        self,
        file: bytes,
        filename: str = "",
        part_number: str = "",
        progress: Progress | None = None,
    ) -> ReaderResult:
        self.usage = {"calls": 0, "input": 0, "output": 0, "cache_write": 0, "cache_read": 0}
        say = progress or (lambda stage, n: None)
        try:
            say("extract", 0)  # agent 1: features, 3D shape analysis, feature list, callouts
            images = await self._images(file)
            # The PDF itself only when it adds something: a CAD sheet's text layer, or no tiles.
            # A scan in the PDF is just one more copy of the picture the tiles already show.
            drawing = [*images.blocks]
            if not images.blocks or images.text_numbers:
                drawing.insert(0, drawing_block(file))
            # Cache the drawing: agent 2's rounds resend the same system prompt and drawing, and a
            # cached prefix is read at a small fraction of the price.
            drawing[-1] = {**drawing[-1], "cache_control": {"type": "ephemeral"}}
            first = await self.aextract(drawing, part_number)
            say("verify", 1)  # agent 2: checks every value, makes its own callout inventory
            gaps = completeness(first, None, images.text_numbers)
            rounds = [
                await self.averify(drawing, first, gaps.message(first_round=True), part_number)
            ]
            gaps = completeness(first, rounds[-1], images.text_numbers)
            # A second look only when something is still provably open: a callout or balloon
            # not accounted for, or the point contour and the table describing different parts.
            # Agent 2's corrections are its answer (re-checking them was the costliest call and
            # rarely changed a value); a text-layer number or an incomplete non-turned feature
            # alone is listed for the engineer instead.
            if gaps.serious():
                say("verify", 2)
                rounds.append(
                    await self.averify(
                        drawing,
                        rounds[-1]["corrected"],
                        gaps.message(first_round=False),
                        part_number,
                    )
                )
                gaps = completeness(first, rounds[-1], images.text_numbers)
        except DrawingReaderError:
            raise
        except Exception as e:  # network, auth, rate limit: the engineer enters values by hand
            log.warning("AI drawing reader failed: %s", e)
            if limit := usage_limit_message(str(e)):
                raise DrawingReaderError(limit) from e
            raise DrawingReaderError(
                f"The AI drawing reader is not available ({type(e).__name__})."
            ) from e
        last = rounds[-1]
        table, notes = reconcile(last["corrected"], last["checks"])
        final = last.get("corrected") or first
        shape = (final.get("drawing") or {}).get("shape_3d") or (first.get("drawing") or {}).get(
            "shape_3d"
        )
        checks = last.get("checks", [])
        notes |= {
            "model": self.model,
            "verdict": last["verdict"],
            "verify_rounds": len(rounds),
            "shape_3d": shape,
            "feature_list": final.get("feature_list") or first.get("feature_list") or [],
            "check_counts": {
                v: sum(1 for c in checks if c.get("verdict") == v)
                for v in ("ok", "wrong", "unsupported", "unclear")
            },
            "usage": self.usage
            | {
                "cost_usd": round(
                    sum(self.usage[k] * PRICES.get(self.model, PRICE)[k] for k in PRICE)
                    / 1_000_000,
                    2,
                )
            },
            "callouts": len(last.get("callouts") or []),
            "balloons": gaps.highest_balloon,
            "unaccounted": gaps.for_engineer(),
            # the last checking round's questions replace earlier ones (they reword the same
            # points); fall back to its corrected table's, then to the first reader's
            "questions": _unique(
                last.get("questions_for_engineer")
                or last["corrected"].get("questions_for_engineer")
                or first.get("questions_for_engineer", [])
            ),
        }
        audit = {
            "drawing_sha256": hashlib.sha256(file).hexdigest(),
            "filename": filename,
            "extractor": first,
            "verifier": rounds,
            "images_sent": images.described,
            "text_layer_numbers": images.text_numbers,
        }
        return ReaderResult(table=table, notes=notes, audit=audit)

    def read(self, file: bytes, filename: str = "") -> TableData:
        return self.read_report(file, filename).table


def _parse_shape(answer: dict[str, Any]) -> None:
    """The non-turned features arrive as JSON text: parse them in place (see app.ai.solid)."""
    shape = (answer.get("drawing") or {}).get("shape_3d")
    if isinstance(shape, dict):
        shape["solid"] = parse_solid(shape.get("solid"))


def parse_contour(raw: Any) -> dict[str, Any]:
    """The point contour (sent as JSON text, or already an object): {"outer": [...], "inner":
    [...]}; anything unreadable becomes an empty contour (the check then notes it is missing)."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw) if raw.strip() else {}
        except json.JSONDecodeError:
            raw = {}
    if not isinstance(raw, dict):
        return {"outer": [], "inner": []}
    return {
        side: [p for p in (raw.get(side) or []) if isinstance(p, dict)]
        for side in ("outer", "inner")
    }


def corrected_table(raw: Any) -> dict[str, Any]:
    """The checking agent's corrected table (sent as JSON text), checked before it is used."""
    table = raw
    if isinstance(raw, str):
        try:
            table = json.loads(raw)
        except json.JSONDecodeError as e:
            raise DrawingReaderError(
                "The checking agent's corrected table was not valid JSON."
            ) from e
    if not isinstance(table, dict) or not isinstance(table.get("features", []), list):
        raise DrawingReaderError("The checking agent's corrected table was not in the right form.")
    if not isinstance(table.get("header", {}), dict):
        raise DrawingReaderError("The checking agent's corrected table had no header.")
    return table


# ---------------------------------------------------------------------- completeness

_NUM = re.compile(r"\d+(?:[.,]\d+)?")
_OPEN = re.compile(r"^\s*(|none|missed|not accounted.*|unaccounted.*|\?)\s*$", re.I)


def _zero_led(tok: str) -> bool:
    """011, 056: form and address numbers, not sizes."""
    return len(tok) > 1 and tok[0] == "0" and tok[1] != "."


def _nums(text: str) -> set[float]:
    out: set[float] = set()
    for m in _NUM.finditer(text or ""):
        tok = m.group(0).replace(",", ".")
        if not _zero_led(tok):
            out.add(round(float(tok), 4))
    return out


# ---------------------------------------------------------------------- contour check

CONTOUR_TOL = 0.02  # mm on the diameter: the contour and the table must describe one part


def _fields(f: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for x in f.get("fields") or []:
        v = x.get("v")
        if isinstance(v, int | float) and not isinstance(v, bool):
            out[str(x.get("name"))] = float(v)
    return out


def _num_v(cell: Any) -> float | None:
    v = cell.get("v") if isinstance(cell, dict) else None
    return float(v) if isinstance(v, int | float) and not isinstance(v, bool) else None


def table_spans(answer: dict[str, Any]) -> list[tuple[float, float, float, float]]:
    """The outside of the part as the feature table gives it: (z0, z1, d0, d1) spans in mm from
    the front face, nominal diameters; second-clamping steps placed from the back face."""
    length = _num_v((answer.get("header") or {}).get("overall_length"))
    feats = answer.get("features") or []
    flip = next((i for i, f in enumerate(feats) if f.get("type") == "flip"), len(feats))
    spans: list[tuple[float, float, float, float]] = []
    for side, part in ((0, feats[:flip]), (1, feats[flip + 1 :])):
        if side == 1 and length is None:
            break
        z = 0.0
        for f in part:
            v = _fields(f)
            if f.get("type") == "od" and "diameter" in v and "length" in v:
                d0 = d1 = v["diameter"]
            elif (
                f.get("type") == "taper"
                and {"diameter_start", "diameter_end", "length"} <= v.keys()
            ):
                d0, d1 = v["diameter_start"], v["diameter_end"]
            else:
                continue
            a, b = z, z + v["length"]
            z = b
            if side == 0:
                spans.append((a, b, d0, d1))
            else:  # measured from the back face
                assert length is not None
                spans.append((length - b, length - a, d1, d0))
    return spans


def contour_gaps(answer: dict[str, Any]) -> list[str]:
    """Where the point contour and the feature table do not describe the same part."""
    contour = answer.get("contour") or {}
    pts = [
        p
        for p in contour.get("outer") or []
        if isinstance(p.get("z"), int | float) and isinstance(p.get("d"), int | float)
    ]
    if not answer.get("features"):
        return []
    if len(pts) < 2:
        return []  # no contour given: nothing to compare (noted separately)
    out: list[str] = []
    length = _num_v((answer.get("header") or {}).get("overall_length"))
    if abs(float(pts[0]["z"])) > 0.011:
        out.append(f"The contour starts at {pts[0]['z']:.3f} mm, not at the front face (0).")
    if length is not None and abs(float(pts[-1]["z"]) - length) > 0.011:
        out.append(
            f"The contour ends at {pts[-1]['z']:.3f} mm, but the overall length is {length:.3f} mm."
        )
    spans = table_spans(answer)
    for a, b in zip(pts, pts[1:], strict=False):
        if b.get("segment") == "arc":
            continue
        z0, z1 = float(a["z"]), float(b["z"])
        if z1 - z0 < 1.0:  # faces, shoulders, chamfers and small corners
            continue
        if abs(float(b["d"]) - float(a["d"])) > 1e-6 and z1 - z0 <= 5.0:
            continue  # a chamfer or short slope at a corner: the table does not draw it
        mid = (z0 + z1) / 2
        d_contour = (float(a["d"]) + float(b["d"])) / 2
        cover = [sp for sp in spans if sp[0] - 1e-6 <= mid <= sp[1] + 1e-6]
        if not cover:
            out.append(
                f"Contour {z0:.3f}–{z1:.3f} mm (Ø{d_contour:.3f}): "
                "no OD or taper in the table there."
            )
            continue
        d_table = min(
            sp[2] + (sp[3] - sp[2]) * (mid - sp[0]) / (sp[1] - sp[0] or 1) for sp in cover
        )
        if abs(d_contour - d_table) > CONTOUR_TOL:
            out.append(
                f"At {mid:.3f} mm from the front face the contour gives Ø{d_contour:.3f}, the "
                f"feature table Ø{d_table:.3f}."
            )
    return out[:20]


def _part_hint(part_number: str) -> str:
    """The part to make, for both agents. On a drawing that lists several part numbers with a
    DIMENSIONS table, it says which row the letters (A, B, C) are read from."""
    if not part_number.strip():
        return ""
    return (
        f"The part to make is {part_number.strip()}. If the drawing lists several part numbers "
        "(a DIMENSIONS table with letters A, B, C), read every letter from the row of THIS part "
        "number, not from another row."
    )


def structure_gaps(answer: dict[str, Any]) -> list[str]:
    """A turned part the program cannot draw or machine as read: no overall length, no OD
    steps, step lengths that do not add up, a thread with no size or length."""
    drawing = answer.get("drawing") or {}
    if drawing.get("not_lathe") or drawing.get("classification") not in (None, "turned part"):
        return []
    feats = answer.get("features") or []
    if not feats:
        return ["No features at all: the feature table is empty."]
    out: list[str] = []
    length = _num_v((answer.get("header") or {}).get("overall_length"))
    if length is None:
        out.append(
            "header.overall_length is null. Read it from the drawing: a number, a letter (e.g. B) "
            "resolved from the DIMENSIONS table for this part number, or the chain of dimensions."
        )
    total = 0.0
    steps = 0
    for f in feats:
        v = _fields(f)
        if f.get("type") in ("od", "taper"):
            steps += 1
            if "length" not in v:
                out.append(f"An {f.get('type')} row has no length.")
            total += v.get("length", 0.0)
            if f.get("type") == "od" and "diameter" not in v:
                out.append("An od row has no diameter.")
        if f.get("type") == "thread":
            names = {str(x.get("name")): x.get("v") for x in f.get("fields") or []}
            if not names.get("size") or not isinstance(names.get("length"), int | float):
                out.append("A thread row has no size or no length (the dashed root lines' length).")
    if not steps:
        out.append("No OD or taper rows: the outside of the part is not described.")
    elif length is not None and abs(total - length) > 0.05:
        out.append(
            f"The OD and taper step lengths add up to {total:.3f} mm, but the overall length is "
            f"{length:.3f} mm."
        )
    return out


@dataclass
class Gaps:
    """What the readers have not accounted for yet."""

    unaccounted: list[str] = field(default_factory=list)  # callouts with no place in the table
    missing_balloons: list[int] = field(default_factory=list)
    first_only: list[str] = field(default_factory=list)  # callouts the checker lost
    text_only: list[str] = field(default_factory=list)  # text-layer numbers nobody accounted for
    contour: list[str] = field(default_factory=list)  # contour and table disagree
    solid: list[str] = field(default_factory=list)  # non-turned features incomplete
    structure: list[str] = field(default_factory=list)  # the part cannot be drawn as read
    no_contour: bool = False  # the reader gave no point contour
    highest_balloon: int | None = None

    def any(self) -> bool:
        return bool(
            self.unaccounted
            or self.missing_balloons
            or self.first_only
            or self.text_only
            or self.contour
            or self.solid
            or self.structure
        )

    def serious(self) -> bool:
        """Gaps worth a second checking round: a callout or balloon not found or not placed, or
        the point contour and the feature table describing different parts."""
        return bool(
            self.unaccounted
            or self.missing_balloons
            or self.first_only
            or self.contour
            or self.structure
        )

    def message(self, *, first_round: bool) -> str:
        lines: list[str] = []
        if self.structure:
            lines.append(
                "The table does not describe a part that can be drawn: " + "; ".join(self.structure)
            )
        if self.unaccounted:
            lines.append("Callouts not accounted for in the table: " + "; ".join(self.unaccounted))
        if self.missing_balloons:
            lines.append(
                "Inspection balloon numbers not found yet: "
                + ", ".join(str(b) for b in self.missing_balloons)
            )
        if self.first_only:
            lines.append(
                "Callouts the first reader listed that your answer does not contain: "
                + "; ".join(self.first_only)
            )
        if self.contour:
            lines.append(
                "The point contour and the feature table disagree (mm from the front face): "
                + "; ".join(self.contour)
            )
        if self.solid:
            lines.append(
                "Non-turned features (drawing.shape_3d.solid) to complete from the dimensioned "
                "views: " + "; ".join(self.solid)
            )
        if self.text_only:
            lines.append(
                ("Numbers in the PDF text layer" if first_round else "Text-layer numbers still")
                + " not accounted for by any reader (the text layer is unreliable, but each "
                "number IS printed on the sheet): " + ", ".join(self.text_only)
            )
        if not lines:
            return ""
        head = "COMPLETENESS CHECK by the program. Account for EACH item below on the drawing."
        return head + "\n- " + "\n- ".join(lines)

    def for_engineer(self) -> list[str]:
        out = [f"Callout not placed in the table: {u}" for u in self.unaccounted]
        out += [f"Balloon {b} not found on the drawing by the AI" for b in self.missing_balloons]
        out += [f"Seen by the first reader only: {x}" for x in self.first_only]
        out += [f"Number printed on the drawing, not accounted for: {x}" for x in self.text_only]
        out += [f"Contour check: {x}" for x in self.contour]
        out += [f"3D model: {x}" for x in self.solid]
        out = [f"Part not complete: {x}" for x in self.structure] + out
        if self.no_contour:
            out.append("No point contour (mm from the front face) was given: compare by eye.")
        return out[:40]


def _balloons(answer: dict[str, Any]) -> set[int]:
    return {
        int(c["balloon"])
        for c in answer.get("callouts") or []
        if isinstance(c.get("balloon"), int) and 0 < c["balloon"] < 500
    }


def completeness(
    first: dict[str, Any], check: dict[str, Any] | None, text_numbers: list[str]
) -> Gaps:
    """Compare the inventories: the latest answer (the checker's, else the first reader's)
    against the balloon numbers 1..N, the first reader's callouts and the PDF text layer."""
    latest = check or first
    g = Gaps()
    for c in latest.get("callouts") or []:
        if _OPEN.match(str(c.get("accounted_for", ""))):
            g.unaccounted.append(str(c.get("text", "")).strip() or "(blank)")
    every = _balloons(first) | _balloons(latest)
    if every:
        g.highest_balloon = max(every)
        found = _balloons(latest)
        g.missing_balloons = [b for b in range(1, g.highest_balloon + 1) if b not in found]
    have = _nums(json.dumps(latest, ensure_ascii=False))
    if check is not None:
        # inventory against inventory: each first-reader callout must be in the checker's list
        listed = [_nums(str(c.get("text", ""))) for c in check.get("callouts") or []]
        for c in first.get("callouts") or []:
            text = str(c.get("text", "")).strip()
            nums = _nums(text)
            if nums and not any(nums <= other for other in listed):
                g.first_only.append(text)
    final = (latest.get("corrected") if check is not None else first) or {}
    g.contour = contour_gaps(final)
    g.solid = solid_gaps(final)
    g.structure = structure_gaps(final)
    g.no_contour = (
        bool(final.get("features")) and len((final.get("contour") or {}).get("outer") or []) < 2
    )
    for tok in text_numbers:
        if _zero_led(tok):
            continue
        v = round(float(tok), 4)
        if v not in have:
            g.text_only.append(f"{v:g}")
    return g


# ---------------------------------------------------------------------- reconciliation


def _unique(items: list[str]) -> list[str]:
    seen: list[str] = []
    for x in items:
        if x and x not in seen:
            seen.append(x)
    return seen


def _cell_value(kind: Kind, v: Any) -> float | str | None:
    """A value the feature table accepts for this kind, or None (dropped, never forced)."""
    if v is None or v == "":
        return None
    if kind == "text":
        return str(v).strip()[:64] or None
    if isinstance(v, str):
        try:
            v = float(v.strip().replace("Ø", "").replace("°", ""))
        except ValueError:
            return None
    if isinstance(v, bool) or not isinstance(v, int | float):
        return None
    if kind in ("mm", "deg") and v < 0:
        return None
    if kind == "deg" and v > 180:
        return None
    return float(v)


def reconcile(
    table: dict[str, Any], checks: list[dict[str, Any]]
) -> tuple[TableData, dict[str, Any]]:
    """Keep only values the last verifier round marked ok or corrected; map to the table."""
    verdicts: dict[tuple[str, int, str], dict[str, Any]] = {}
    for c in checks:
        m = _PATH.match(c.get("path", "").strip())
        if m:
            vkey = ("h", -1, m.group(1)) if m.group(1) else ("f", int(m.group(2)), m.group(3))
            verdicts[vkey] = c

    drawing = table.get("drawing", {})
    notes: dict[str, Any] = {
        "classification": drawing.get("classification"),
        "not_lathe": drawing.get("not_lathe") or "",
        "drawing_number": drawing.get("number"),
        "issue": drawing.get("issue"),
        "title": drawing.get("title"),
        "not_in_table": list(table.get("not_in_table", [])),
        "general_tolerances": list(table.get("general_tolerances", [])),
        "evidence": {},
        "low_confidence": [],
        "dropped": [],
    }
    if drawing.get("classification") != "turned part" and not notes["not_lathe"]:
        notes["not_lathe"] = f"The drawing looks like: {drawing.get('classification')}."

    def take(key: tuple[str, int, str], label: str, kind: Kind, val: dict[str, Any]) -> Any:
        v = _cell_value(kind, val.get("v"))
        if v is None:
            return None
        check = verdicts.get(key)
        if check is None or check.get("verdict") not in _KEEP:
            why = check.get("verdict") if check else "not checked"
            notes["dropped"].append(f"{label}: {val.get('v')} ({why})")
            return None
        notes["evidence"][label] = val.get("evidence", "")
        if float(val.get("confidence") or 0) < LOW_CONFIDENCE:
            notes["low_confidence"].append(label)
        return v

    header: dict[str, Any] = {}
    for key, label, kind in HEADER_FIELDS:
        val = table.get("header", {}).get(key) or {}
        header[key] = {
            "ai": take(("h", -1, key), label, kind, val),
            "value": None,
            "confirmed": False,
        }

    features: list[dict[str, Any]] = []
    if not notes["not_lathe"]:
        for i, f in enumerate(table.get("features", [])):
            ftype = f.get("type")
            if ftype not in FEATURE_TYPES:
                continue
            flabel, fdefs = FEATURE_TYPES[ftype]
            given = {x.get("name"): x for x in f.get("fields", [])}
            cells = {}
            for key, label, kind in fdefs:
                where = f"Feature {len(features) + 1} ({flabel}) {label}"
                ai = take(("f", i, key), where, kind, given.get(key) or {})
                cells[key] = {"ai": ai, "value": None, "confirmed": False}
            features.append({"type": ftype, "fields": cells})

    data: dict[str, Any] = {"header": header, "features": features[:200]}
    if not notes["not_lathe"] and (contour := _contour(table.get("contour"))):
        data["contour"] = contour
    shape = drawing.get("shape_3d") or {}
    if not notes["not_lathe"] and (solid := parse_solid(shape.get("solid"))):
        data["solid"] = solid
    return TableData.model_validate(data), notes


def _contour(raw: Any) -> dict[str, list[dict[str, Any]]] | None:
    """The point contour, cleaned (only well-formed points; never forced)."""
    if not isinstance(raw, dict):
        return None
    out: dict[str, list[dict[str, Any]]] = {"outer": [], "inner": []}
    for side in ("outer", "inner"):
        for p in raw.get(side) or []:
            z, d = p.get("z"), p.get("d")
            if not all(isinstance(v, int | float) and not isinstance(v, bool) for v in (z, d)):
                continue
            if not (0 <= z <= 10000 and 0 <= d <= 10000):
                continue
            seg = p.get("segment") if p.get("segment") in ("start", "line", "arc") else "line"
            r = p.get("radius")
            out[side].append(
                {
                    "z": round(float(z), 4),
                    "d": round(float(d), 4),
                    "segment": seg,
                    "radius": float(r) if isinstance(r, int | float) and r > 0 else None,
                    "evidence": str(p.get("evidence") or "")[:200],
                }
            )
        out[side] = out[side][:400]
    return out if out["outer"] or out["inner"] else None
