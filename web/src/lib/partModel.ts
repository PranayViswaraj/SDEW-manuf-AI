/**
 * The part as the feature table describes it: process plan rows (OP10 front side, OP20 after
 * "Turn part around"), the characteristics list (every dimension with its tolerance and the
 * size the program cuts) and a turned outline for the 3D preview.
 *
 * Mirrors the program generator's rules (server/app/gcode/generator.py): Z0 is each clamping's
 * finished face, OD steps are listed from that face with their own lengths, bores largest first
 * with depths from the face, a chamfer / radius / cone sits on the front corner of the OD or bore
 * after it, and a toleranced size is cut in the middle of its tolerance band.
 */
import type { Cell, ContourPoint, FeatureTableData, SolidFeature } from '../api/types';

export type Op = 'OP10' | 'OP20';

export interface PlanRow {
  id: string; // F1, F2…
  feature: number; // row in the table (1-based)
  type: string; // od, bore…
  typeLabel: string;
  nominal: string;
  tol: string | null;
  zFrom: number | null;
  zTo: number | null;
  length: number | null;
  /** Drawing dimensions that belong to this feature ("Ø27.00, 7.40"), or why there are none. */
  drawing: string;
  /** Where it is on the part (p from the front face), for highlighting. */
  span: [number, number] | null;
  /** Derived from the table (a shoulder between two OD steps), not a row of its own. */
  derived?: boolean;
}

export interface Characteristic {
  no: number;
  tag: string; // D1, D2…
  label: string; // "Ø27.00", "8.00", "1.0×45°"
  what: string; // "OD 1 diameter"
  op: Op;
  feature: number;
  nominal: number;
  upper: number | null; // tolerance, e.g. +0.000
  lower: number | null; // tolerance, e.g. -0.050
  /** The size the program cuts (middle of the tolerance band), for sizes the program writes. */
  programmed: number | null;
  /** Diameter the program writes as an X word (looked up in the program text). */
  xWord: boolean;
  /** The AI agents' reading of the same value (a second, independent reading), if any. */
  ai: number | null;
  /** The engineer has ticked the value as checked against the drawing. */
  confirmed: boolean;
  /** Only the AI has given this value so far (not yet accepted by the engineer). */
  pending: boolean;
  /** Where it is on the part (p from the front face), for highlighting. */
  span: [number, number] | null;
}

export interface PartModel {
  length: number | null;
  maxDia: number | null;
  bar: number | null;
  material: string | null;
  op10: PlanRow[];
  op20: PlanRow[];
  chars: Characteristic[];
  /** Outer and inner outline in part coordinates: p from 0 (front face) to length, r = radius. */
  outer: [number, number][];
  inner: [number, number][];
  /** The AI's point contour (mm from the front face), when the table has one. */
  contour: { outer: ContourPoint[]; inner: ContourPoint[] } | null;
  /** Where the point contour and the feature table disagree (empty: they agree). */
  contourCheck: string[];
  /** Non-turned features (cross holes, saddle cuts, flats ...) as the AI read them. */
  solid: SolidFeature[];
  /** Threads on the part (part coordinates): drawn as dashed root lines, cut as teeth in 3D. */
  threads: ThreadSpan[];
  /** How each outer point is reached (from the point contour), for radius labels. */
  outerArcs: (number | null)[];
  /** Why the part cannot be drawn exactly as read (empty: it can). With no overall length or no
   *  OD steps there is no model at all: never a guessed one. */
  issues: string[];
}

export interface ThreadSpan {
  p0: number;
  p1: number;
  /** Major and root (minor) diameter, mm. */
  major: number;
  minor: number;
  pitch: number | null;
  /** e.g. "M12×1.5-6g" */
  label: string;
  internal: boolean;
  /** "LH" on the drawing: a left-hand thread */
  leftHand: boolean;
}

/** ISO metric root diameter: external d3 = d − 1.22687·P, internal D1 = D − 1.08253·P. */
export function threadMinor(major: number, pitch: number, internal = false): number {
  return r3(major - (internal ? 1.08253 : 1.22687) * pitch);
}
/** ISO coarse pitches by nominal size, for a thread given as "M12" alone. */
const COARSE: Record<number, number> = {
  3: 0.5,
  4: 0.7,
  5: 0.8,
  6: 1,
  8: 1.25,
  10: 1.5,
  12: 1.75,
  14: 2,
  16: 2,
  18: 2.5,
  20: 2.5,
  22: 2.5,
  24: 3,
  27: 3,
  30: 3.5,
  33: 3.5,
  36: 4,
  42: 4.5,
  48: 5,
};

const TYPE_LABEL: Record<string, string> = {
  od: 'OD turn',
  taper: 'Taper turn',
  bore: 'Bore',
  face: 'Face',
  chamfer: 'Chamfer',
  radius: 'Radius',
  fillet: 'Fillet (inside corner)',
  groove: 'Groove',
  thread: 'Thread',
  drill: 'Drill',
  cone: 'Cone / countersink',
  face_groove: 'Face groove',
  bore_groove: 'Bore groove',
};

const val = (c: Cell | undefined) => (c ? (c.value ?? c.ai) : null);
function toNum(v: unknown): number | null {
  if (typeof v === 'number' && Number.isFinite(v)) return v;
  if (typeof v === 'string' && v.trim() !== '' && Number.isFinite(Number(v))) return Number(v);
  return null;
}
const num = (c: Cell | undefined): number | null => toNum(val(c));
/** The AI reading, whether it is pending and whether the engineer ticked it, for one cell. */
function meta(c: Cell | undefined) {
  return {
    ai: c ? toNum(c.ai) : null,
    confirmed: !!c?.confirmed,
    pending: !!c && (c.value === null || c.value === '') && c.ai !== null,
  };
}
const r3 = (v: number) => Math.round(v * 1000) / 1000;
/** Middle of the tolerance band, else the nominal (as the generator cuts it). */
export function midTol(nominal: number, plus: number | null, minus: number | null): number {
  return plus !== null && minus !== null ? r3(nominal + (plus + minus) / 2) : nominal;
}
const f2 = (v: number) => v.toFixed(2);
const tolText = (p: number | null, m: number | null) =>
  p === null && m === null ? null : `${sign(p ?? 0)} / ${sign(m ?? 0)}`;
const sign = (v: number) => `${v >= 0 ? '+' : '−'}${Math.abs(v).toFixed(2)}`;

export function buildPartModel(data: FeatureTableData | null | undefined): PartModel {
  const h = data?.header ?? {};
  const length = num(h.overall_length);
  const bar = num(h.bar_diameter);
  const mat = val(h.material_grade);
  const out: PartModel = {
    length,
    maxDia: null,
    bar,
    material: typeof mat === 'string' && mat ? mat : null,
    op10: [],
    op20: [],
    chars: [],
    outer: [],
    inner: [],
    contour: null,
    contourCheck: [],
    solid: data?.solid ?? [],
    threads: [],
    outerArcs: [],
    issues: [],
  };
  const feats = data?.features ?? [];
  const flip = feats.findIndex((f) => f.type === 'flip');
  const sides: { op: Op; from: number; list: typeof feats }[] = [
    { op: 'OP10', from: 0, list: flip >= 0 ? feats.slice(0, flip) : feats },
  ];
  if (flip >= 0) sides.push({ op: 'OP20', from: flip + 1, list: feats.slice(flip + 1) });

  let fId = 0;
  let dNo = 0;
  const addChar = (
    c: Omit<Characteristic, 'no' | 'tag' | 'ai' | 'confirmed' | 'pending' | 'span'>,
    cell?: Cell,
  ) => {
    dNo++;
    out.chars.push({ ...c, ...meta(cell), span: null, no: dNo, tag: `D${dNo}` });
  };
  if (length !== null)
    addChar(
      {
        label: f2(length),
        what: 'Overall length',
        op: flip >= 0 ? 'OP20' : 'OP10',
        feature: 0,
        nominal: length,
        upper: null,
        lower: null,
        programmed: length,
        xWord: false,
      },
      h.overall_length,
    );

  // turned intervals, part coordinates (p from the front face), for the outline
  const odSpans: Span[] = [];
  const nominalSpans: Span[] = []; // the drawing's sizes, for the contour check
  const holeSpans: Span[] = [];

  // face grooves from the table rows (the engineer's values) are drawn in 3D, in place of the
  // AI's own 3D list entries for them
  const faceGrooves: SolidFeature[] = [];
  for (const side of sides) {
    const rows = side.op === 'OP10' ? out.op10 : out.op20;
    const toPart = (z: number) => (side.op === 'OP10' ? -z : length !== null ? length + z : -z);
    const partSpan = (z0: number, z1: number): [number, number] => {
      const a = toPart(z0);
      const b = toPart(z1);
      return [Math.min(a, b), Math.max(a, b)];
    };
    let lastOd: { dia: number; z: number } | null = null;
    let zOd = 0;
    let boreDepth = 0;
    let pending: { row: PlanRow; axial: number } | null = null;
    // Z of the OD step with a given nominal diameter (for threads)
    const odAt: { nom: number; z: number }[] = [];
    const boreAt: { nom: number; z: number }[] = [];
    side.list.forEach((f, k) => {
      const n = side.from + k + 1;
      const c = f.fields;
      const tp = num(c.tol_plus);
      const tm = num(c.tol_minus);
      const row: PlanRow = {
        id: `F${++fId}`,
        feature: n,
        type: f.type,
        typeLabel: TYPE_LABEL[f.type] ?? f.type,
        nominal: '',
        tol: tolText(tp, tm),
        zFrom: null,
        zTo: null,
        length: null,
        drawing: '',
        span: null,
      };
      const place = (z0: number, z1: number) => {
        row.zFrom = r3(z0);
        row.zTo = r3(z1);
        row.length = Math.abs(z1 - z0) > 1e-9 ? r3(Math.abs(z1 - z0)) : null;
        row.span = partSpan(z0, z1);
        if (pending) {
          pending.row.zFrom = r3(z0);
          pending.row.zTo = r3(z0 - pending.axial);
          pending.row.length = pending.axial || null;
          pending.row.span = partSpan(z0, z0 - pending.axial);
          pending = null;
        }
      };
      if (f.type === 'chamfer') {
        const s = num(c.size);
        const a = num(c.angle);
        row.nominal = s !== null ? `${s} × ${a ?? 45}°` : '';
        if (s !== null)
          addChar(
            {
              label: `${f2(s)}×${a ?? 45}°`,
              what: `Chamfer (row ${n})`,
              op: side.op,
              feature: n,
              nominal: s,
              upper: tp,
              lower: tm,
              programmed: null,
              xWord: false,
            },
            c.size,
          );
        pending = { row, axial: s ?? 0 };
      } else if (f.type === 'radius') {
        const r = num(c.radius);
        row.nominal = r !== null ? `R${r}` : '';
        if (r !== null)
          addChar(
            {
              label: `R${r}`,
              what: `Radius (row ${n})`,
              op: side.op,
              feature: n,
              nominal: r,
              upper: tp,
              lower: tm,
              programmed: null,
              xWord: false,
            },
            c.radius,
          );
        pending = { row, axial: r ?? 0 };
      } else if (f.type === 'fillet') {
        // the inside radius at the root of the shoulder behind the step before it
        const r = num(c.radius);
        row.nominal = r !== null ? `R${r} (shoulder root)` : '';
        if (r !== null)
          addChar(
            {
              label: `R${r}`,
              what: `Fillet (row ${n})`,
              op: side.op,
              feature: n,
              nominal: r,
              upper: tp,
              lower: tm,
              programmed: null,
              xWord: false,
            },
            c.radius,
          );
      } else if (f.type === 'cone') {
        const d = num(c.diameter);
        const a = num(c.angle);
        row.nominal = d !== null ? `Ø${d} mouth, ${a ?? '?'}° from axis` : '';
        if (d !== null)
          addChar(
            {
              label: `Ø${f2(d)}`,
              what: `Cone mouth (row ${n})`,
              op: side.op,
              feature: n,
              nominal: d,
              upper: tp,
              lower: tm,
              programmed: midTol(d, tp, tm),
              xWord: true,
            },
            c.diameter,
          );
        if (a !== null)
          addChar(
            {
              label: `${a}°`,
              what: `Cone angle (row ${n})`,
              op: side.op,
              feature: n,
              nominal: a,
              upper: null,
              lower: null,
              programmed: null,
              xWord: false,
            },
            c.angle,
          );
        pending = { row, axial: 0 };
      } else if (f.type === 'taper') {
        const d0 = num(c.diameter_start);
        const d1 = num(c.diameter_end);
        const ln = num(c.length) ?? 0;
        const a = num(c.angle);
        row.nominal =
          d0 !== null && d1 !== null ? `Ø${d0} → Ø${d1}${a !== null ? `, ${a}°/side` : ''}, L ${ln}` : '';
        if (d0 !== null && lastOd && lastOd.dia < d0 - 1e-9)
          rows.push({
            id: '',
            feature: n,
            type: 'shoulder',
            typeLabel: 'Shoulder face',
            nominal: `Ø${lastOd.dia} / Ø${d0}`,
            tol: null,
            zFrom: r3(-zOd),
            zTo: r3(-zOd),
            length: null,
            drawing: '',
            span: partSpan(-zOd, -zOd),
            derived: true,
          });
        place(-zOd, -(zOd + ln));
        const what = (end: string) => `Taper ${end} (row ${n})`;
        if (d0 !== null)
          addChar(
            {
              label: `Ø${f2(d0)}`,
              what: what('front'),
              op: side.op,
              feature: n,
              nominal: d0,
              upper: tp,
              lower: tm,
              programmed: midTol(d0, tp, tm),
              xWord: true,
            },
            c.diameter_start,
          );
        if (d1 !== null)
          addChar(
            {
              label: `Ø${f2(d1)}`,
              what: what('end'),
              op: side.op,
              feature: n,
              nominal: d1,
              upper: tp,
              lower: tm,
              programmed: midTol(d1, tp, tm),
              xWord: true,
            },
            c.diameter_end,
          );
        if (ln)
          addChar(
            {
              label: f2(ln),
              what: `Taper length (row ${n})`,
              op: side.op,
              feature: n,
              nominal: ln,
              upper: null,
              lower: null,
              programmed: null,
              xWord: false,
            },
            c.length,
          );
        if (a !== null)
          addChar(
            {
              label: `${a}°`,
              what: `Taper angle per side (row ${n})`,
              op: side.op,
              feature: n,
              nominal: a,
              upper: null,
              lower: null,
              programmed: null,
              xWord: false,
            },
            c.angle,
          );
        if (d0 !== null && d1 !== null) {
          odSpans.push(
            span(toPart(-zOd), toPart(-(zOd + ln)), midTol(d0, tp, tm) / 2, midTol(d1, tp, tm) / 2),
          );
          nominalSpans.push(span(toPart(-zOd), toPart(-(zOd + ln)), d0 / 2, d1 / 2));
          out.maxDia = Math.max(out.maxDia ?? 0, d0, d1);
          lastOd = { dia: d1, z: -(zOd + ln) };
        }
        zOd += ln;
      } else if (f.type === 'od') {
        const d = num(c.diameter);
        const ln = num(c.length) ?? 0;
        row.nominal = d !== null ? `Ø${d} × ${ln}` : '';
        if (d !== null && lastOd && lastOd.dia < d)
          rows.push({
            id: '',
            feature: n,
            type: 'shoulder',
            typeLabel: 'Shoulder face',
            nominal: `Ø${lastOd.dia} / Ø${d}`,
            tol: null,
            zFrom: r3(-zOd),
            zTo: r3(-zOd),
            length: null,
            drawing: '',
            span: partSpan(-zOd, -zOd),
            derived: true,
          });
        place(-zOd, -(zOd + ln));
        if (d !== null) {
          lastOd = { dia: d, z: -zOd };
          const cut = midTol(d, tp, tm);
          addChar(
            {
              label: `Ø${f2(d)}`,
              what: `OD (row ${n})`,
              op: side.op,
              feature: n,
              nominal: d,
              upper: tp,
              lower: tm,
              programmed: cut,
              xWord: true,
            },
            c.diameter,
          );
          odAt.push({ nom: d, z: -zOd });
          odSpans.push(span(toPart(-zOd), toPart(-(zOd + ln)), cut / 2));
          nominalSpans.push(span(toPart(-zOd), toPart(-(zOd + ln)), d / 2));
          out.maxDia = Math.max(out.maxDia ?? 0, d);
        }
        if (ln)
          addChar(
            {
              label: f2(ln),
              what: `OD length (row ${n})`,
              op: side.op,
              feature: n,
              nominal: ln,
              upper: null,
              lower: null,
              programmed: null,
              xWord: false,
            },
            c.length,
          );
        zOd += ln;
      } else if (f.type === 'bore') {
        const d = num(c.diameter);
        const depth = num(c.depth) ?? boreDepth;
        row.nominal = d !== null ? `Ø${d} to depth ${depth}` : '';
        place(-boreDepth, -depth);
        if (d !== null) {
          boreAt.push({ nom: d, z: -boreDepth });
          const cut = midTol(d, tp, tm);
          addChar(
            {
              label: `Ø${f2(d)}`,
              what: `Bore (row ${n})`,
              op: side.op,
              feature: n,
              nominal: d,
              upper: tp,
              lower: tm,
              programmed: cut,
              xWord: true,
            },
            c.diameter,
          );
          holeSpans.push(span(toPart(-boreDepth), toPart(-depth), cut / 2));
        }
        addChar(
          {
            label: f2(depth),
            what: `Bore depth (row ${n})`,
            op: side.op,
            feature: n,
            nominal: depth,
            upper: null,
            lower: null,
            programmed: null,
            xWord: false,
          },
          c.depth,
        );
        boreDepth = depth;
      } else if (f.type === 'drill') {
        const d = num(c.diameter);
        const depth = num(c.depth);
        row.nominal = d !== null ? `Ø${d} drill${depth !== null ? `, depth ${depth}` : ''}` : '';
        place(0, -(depth ?? 0));
        if (d !== null) {
          addChar(
            {
              label: `Ø${f2(d)}`,
              what: `Drill (row ${n})`,
              op: side.op,
              feature: n,
              nominal: d,
              upper: tp,
              lower: tm,
              programmed: null,
              xWord: false,
            },
            c.diameter,
          );
          if (depth !== null) holeSpans.push(span(toPart(0), toPart(-depth), d / 2));
        }
      } else if (f.type === 'groove') {
        const d = num(c.diameter);
        const w = num(c.width) ?? 0;
        const pos = num(c.position) ?? 0;
        row.nominal = d !== null ? `Ø${d} × ${w} wide` : '';
        place(-pos, -(pos + w));
        if (d !== null) {
          addChar(
            {
              label: `Ø${f2(d)}`,
              what: `Groove (row ${n})`,
              op: side.op,
              feature: n,
              nominal: d,
              upper: tp,
              lower: tm,
              programmed: midTol(d, tp, tm),
              xWord: true,
            },
            c.diameter,
          );
          odSpans.push(span(toPart(-pos), toPart(-(pos + w)), midTol(d, tp, tm) / 2));
        }
        if (w)
          addChar(
            {
              label: f2(w),
              what: `Groove width (row ${n})`,
              op: side.op,
              feature: n,
              nominal: w,
              upper: null,
              lower: null,
              programmed: null,
              xWord: false,
            },
            c.width,
          );
      } else if (f.type === 'bore_groove') {
        // a groove in the bore wall: the hole is bigger over its width
        const d = num(c.diameter);
        const w = num(c.width) ?? 0;
        const pos = num(c.position) ?? 0;
        row.nominal = d !== null ? `Ø${d} × ${w} wide (in the bore)` : '';
        place(-pos, -(pos + w));
        if (d !== null) {
          addChar(
            {
              label: `Ø${f2(d)}`,
              what: `Bore groove (row ${n})`,
              op: side.op,
              feature: n,
              nominal: d,
              upper: tp,
              lower: tm,
              programmed: midTol(d, tp, tm),
              xWord: true,
            },
            c.diameter,
          );
          holeSpans.push(span(toPart(-pos), toPart(-(pos + w)), midTol(d, tp, tm) / 2));
        }
        if (w)
          addChar(
            {
              label: f2(w),
              what: `Bore groove width (row ${n})`,
              op: side.op,
              feature: n,
              nominal: w,
              upper: null,
              lower: null,
              programmed: null,
              xWord: false,
            },
            c.width,
          );
      } else if (f.type === 'face_groove') {
        // a ring cut into this clamping's face with an axial blade; not part of the profile
        const dOut = num(c.outer_diameter);
        const dIn = num(c.inner_diameter);
        const depth = num(c.depth) ?? 0;
        row.nominal =
          dOut !== null && dIn !== null
            ? `Ø${dOut} / Ø${dIn} × ${depth} deep, in the ${side.op === 'OP10' ? 'front' : 'back'} face`
            : '';
        row.zFrom = 0;
        row.zTo = r3(-depth);
        row.length = depth || null;
        row.span = partSpan(0, -depth);
        const ch = (
          label: string,
          what: string,
          nominal: number,
          cell: Cell | undefined,
          tol: boolean,
          xWord: boolean,
        ) =>
          addChar(
            {
              label,
              what: `${what} (row ${n})`,
              op: side.op,
              feature: n,
              nominal,
              upper: tol ? tp : null,
              lower: tol ? tm : null,
              programmed: xWord ? midTol(nominal, tol ? tp : null, tol ? tm : null) : null,
              xWord,
            },
            cell,
          );
        // the row's tolerance is the depth's (the tight one on an O-ring groove)
        if (depth) ch(f2(depth), 'Face groove depth', depth, c.depth, true, false);
        if (dOut !== null) ch(`Ø${f2(dOut)}`, 'Face groove outer Ø', dOut, c.outer_diameter, false, true);
        if (dIn !== null) ch(`Ø${f2(dIn)}`, 'Face groove inner Ø', dIn, c.inner_diameter, false, true);
        if (dOut !== null && dIn !== null && depth > 0)
          faceGrooves.push({
            kind: 'face_groove',
            z: null,
            z_from: null,
            z_to: null,
            diameter: dOut,
            diameter_end: dIn,
            width: null,
            depth,
            radius: null,
            across_flats: null,
            pcd: null,
            angle: null,
            tilt: null,
            count: 1,
            through: true,
            end: side.op === 'OP10' ? 'front' : 'back',
            evidence: `feature table row ${n}`,
          });
      } else if (f.type === 'thread') {
        const size = String(val(c.size) ?? '');
        const pitch = num(c.pitch);
        const ln = num(c.length) ?? 0;
        row.nominal = `${size}${pitch ? ` × ${pitch}` : ''}${val(c.tol_class) ? ` ${val(c.tol_class)}` : ''}`;
        const major = Number(size.toUpperCase().match(/M(\d+(?:\.\d+)?)/)?.[1]);
        const at = odAt.find((o) => Math.abs(o.nom - major) < 0.011);
        // an internal thread: on a bore whose size is the thread's minor diameter
        const inside = at ? undefined : boreAt.find((o) => o.nom < major && major - o.nom < 0.2 * major + 1);
        const p = pitch ?? (Number.isFinite(major) ? (COARSE[major] ?? null) : null);
        const from = at ?? inside;
        if (from) {
          place(from.z, from.z - ln);
          if (ln > 0 && Number.isFinite(major)) {
            const [a, b] = partSpan(from.z, from.z - ln);
            const cls = val(c.tol_class);
            out.threads.push({
              p0: a,
              p1: b,
              major,
              minor: p ? threadMinor(major, p, !!inside) : r3(major * 0.85),
              pitch: p,
              label: `M${major}${p ? `×${p}` : ''}${cls ? `-${cls}` : ''}`,
              internal: !!inside,
              leftHand: /\bLH\b/i.test(`${size} ${cls ?? ''}`),
            });
          }
        } else
          out.issues.push(
            `Thread ${size || '(no size)'} (row ${n}): no OD or bore of that size before it to cut it on.`,
          );
        if (!ln) out.issues.push(`Thread ${size || ''} (row ${n}) has no length.`);
      } else if (f.type === 'face') {
        const pos = num(c.position) ?? 0;
        row.nominal = pos ? `at ${pos}` : side.op === 'OP10' ? 'front face' : 'back face';
        place(-pos, -pos);
        row.length = null;
      } else return;
      rows.push(row);
    });
  }

  let id = 0;
  for (const r of [...out.op10, ...out.op20]) {
    r.id = `F${++id}`;
    const mine = out.chars.filter((ch) => ch.feature === r.feature && !r.derived);
    r.drawing = r.derived
      ? 'derived from the OD steps'
      : mine.length
        ? mine.map((ch) => ch.label).join(', ')
        : '–';
    for (const ch of mine) ch.span ??= r.span;
  }
  for (const ch of out.chars) if (ch.feature === 0 && length !== null) ch.span = [0, length];
  void fId;

  // What stops the part being drawn exactly as read. No length or no OD: no model at all.
  if (length === null) out.issues.push('The overall length has not been read.');
  if (!odSpans.length) out.issues.push('No OD steps: the outside of the part has not been read.');
  if (length !== null && odSpans.length) {
    const odTotal = sides.reduce(
      (t, sd) =>
        t +
        sd.list
          .filter((f) => f.type === 'od' || f.type === 'taper')
          .reduce((u, f) => u + (num(f.fields.length) ?? 0), 0),
      0,
    );
    if (Math.abs(odTotal - length) > 0.05)
      out.issues.push(
        `The OD step lengths add up to ${odTotal.toFixed(3)} mm, the overall length is ${length.toFixed(3)} mm.`,
      );
  }
  const buildable = length !== null && length > 0 && odSpans.length > 0;
  out.outer = buildable ? outline(odSpans, length, (bar ?? out.maxDia ?? 0) / 2, 'outer') : [];
  out.inner = buildable ? outline(holeSpans, length, 0, 'inner') : [];
  out.outerArcs = out.outer.map(() => null);
  if (!buildable) out.threads = [];

  // The AI's point contour: checked against the table; when they agree it draws the part (it
  // has the chamfers, radii and exact corner points the table only implies), else the table's
  // own outline is drawn and the disagreement is shown.
  const c = data?.contour;
  if (c && c.outer.length >= 2) {
    out.contour = c;
    out.contourCheck = checkContour(c.outer, nominalSpans, length);
    if (buildable && !out.contourCheck.length) {
      out.outer = c.outer.map((p) => [p.z, p.d / 2]);
      out.outerArcs = c.outer.map((p) => (p.segment === 'arc' ? (p.radius ?? null) : null));
      if (c.inner.length >= 2)
        out.inner = fullLength(
          c.inner.map((p) => [p.z, p.d / 2]),
          length,
        );
    } else if (buildable)
      out.issues.push(
        "The AI's point contour does not match the feature table: the part is drawn from the table.",
      );
  }
  if (faceGrooves.length) out.solid = [...out.solid.filter((f) => f.kind !== 'face_groove'), ...faceGrooves];
  return out;
}

/** An inside outline from the front face to the back face: a bore or recess that opens in one
 *  face only is closed at the axis over the rest of the length. */
function fullLength(pts: [number, number][], length: number | null): [number, number][] {
  if (!pts.length || length === null) return pts;
  const out = pts[0][0] > pts[pts.length - 1][0] ? [...pts].reverse() : [...pts];
  if (out[0][0] > 1e-6) out.unshift([0, 0], [out[0][0], 0]);
  const last = out[out.length - 1][0];
  if (last < length - 1e-6) out.push([last, 0], [length, 0]);
  return out;
}

type Span = { p0: number; p1: number; r0: number; r1: number };

/** A turned span from part position a (radius ra) to b (radius rb, default ra: a cylinder). */
function span(a: number, b: number, ra: number, rb = ra): Span {
  return a <= b ? { p0: a, p1: b, r0: ra, r1: rb } : { p0: b, p1: a, r0: rb, r1: ra };
}

const rAt = (s: Span, p: number) =>
  s.p1 === s.p0 ? s.r0 : s.r0 + ((s.r1 - s.r0) * (p - s.p0)) / (s.p1 - s.p0);

/** Stepped outline over the part length: turned spans, gaps at the bar (outer) or axis (inner). */
function outline(
  spans: Span[],
  length: number | null,
  gap: number,
  side: 'outer' | 'inner',
): [number, number][] {
  const L = length ?? Math.max(0, ...spans.map((s) => s.p1));
  if (!L) return [];
  const cuts = new Set([0, L]);
  for (const s of spans) {
    if (s.p0 > 0 && s.p0 < L) cuts.add(s.p0);
    if (s.p1 > 0 && s.p1 < L) cuts.add(s.p1);
  }
  const ps = [...cuts].sort((a, b) => a - b);
  const pts: [number, number][] = [];
  for (let i = 0; i < ps.length - 1; i++) {
    const mid = (ps[i] + ps[i + 1]) / 2;
    const cover = spans.filter((s) => s.p0 <= mid && s.p1 >= mid);
    if (!cover.length) {
      pts.push([ps[i], gap], [ps[i + 1], gap]);
      continue;
    }
    // the material left: the smallest outside / largest inside span over this interval
    const pick = cover.reduce((a, b) =>
      side === 'outer' ? (rAt(b, mid) < rAt(a, mid) ? b : a) : rAt(b, mid) > rAt(a, mid) ? b : a,
    );
    pts.push([ps[i], rAt(pick, ps[i])], [ps[i + 1], rAt(pick, ps[i + 1])]);
  }
  return pts;
}

/** Where the contour and the table's outside disagree by more than 0.02 mm on the diameter
 *  (same rule as the server's check). */
function checkContour(pts: ContourPoint[], spans: Span[], length: number | null): string[] {
  const out: string[] = [];
  if (Math.abs(pts[0].z) > 0.011) out.push(`The contour starts at ${pts[0].z.toFixed(3)} mm, not at 0.`);
  const last = pts[pts.length - 1];
  if (length !== null && Math.abs(last.z - length) > 0.011)
    out.push(`The contour ends at ${last.z.toFixed(3)} mm; the overall length is ${length.toFixed(3)} mm.`);
  for (let i = 1; i < pts.length; i++) {
    const a = pts[i - 1];
    const b = pts[i];
    // faces, shoulders and corners (chamfers / short slopes the table does not draw) are skipped
    if (b.segment === 'arc' || b.z - a.z < 1 || (Math.abs(b.d - a.d) > 1e-6 && b.z - a.z <= 5)) continue;
    const mid = (a.z + b.z) / 2;
    const dc = (a.d + b.d) / 2;
    const cover = spans.filter((s) => s.p0 - 1e-6 <= mid && mid <= s.p1 + 1e-6);
    if (!cover.length) {
      out.push(`${a.z.toFixed(3)}–${b.z.toFixed(3)} mm (Ø${dc.toFixed(3)}): nothing in the table there.`);
      continue;
    }
    const dt = Math.min(...cover.map((s) => 2 * rAt(s, mid)));
    if (Math.abs(dc - dt) > 0.02)
      out.push(`At ${mid.toFixed(3)} mm: contour Ø${dc.toFixed(3)}, table Ø${dt.toFixed(3)}.`);
  }
  return out;
}

/** X words of a program (diameters), to show which sizes it really cuts and on which line. */
export function xWords(text: string | null | undefined): Map<string, number> {
  const m = new Map<string, number>();
  if (!text) return m;
  text.split(/\r?\n/).forEach((ln, i) => {
    const code = ln.replace(/\([^)]*\)/g, '');
    for (const x of code.matchAll(/X(-?\d*\.?\d+)/gi)) {
      const key = Number(x[1]).toFixed(3);
      if (!m.has(key)) m.set(key, i + 1);
    }
  });
  return m;
}
