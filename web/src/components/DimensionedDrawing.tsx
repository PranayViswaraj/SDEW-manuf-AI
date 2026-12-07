/**
 * The part as a dimensioned drawing: the outline (front face Z0 on the left), every diameter
 * inside its step, chamfers / radii / tapers / threads called out above with their angles, and
 * every length measured from the front face, stacked underneath (baseline dimensioning).
 * Bores and recesses dashed (hidden) with their diameter and depth; threads as dashed root lines.
 * Corner coordinates (Z, X) on click or all at once.
 *
 * Everything is measured from the part model itself (the outline the 3D view and the program
 * use), so what is labelled is exactly what is drawn.
 */
import { useMemo, useState } from 'react';
import type { PartModel } from '../lib/partModel';

const W = 1100;
const PAD = 64;
const NOTE = '#7c3aed';
const INK = '#1e293b';
const DIM = '#334155';
const HOLE = '#9a3412';
const MONO = 'ui-monospace, SFMono-Regular, Menlo, Consolas, monospace';
const f3 = (v: number) => v.toFixed(3);
/** 1 -> "1", 0.30 -> "0.3", 3.4337 -> "3.434" */
const nice = (v: number) => String(Math.round(v * 1000) / 1000);
const deg = (rad: number) => nice((rad * 180) / Math.PI);

type Pt = [number, number];
interface Seg {
  a: Pt;
  b: Pt;
  kind: 'face' | 'cyl' | 'chamfer' | 'taper' | 'arc';
  radius: number | null;
}

/** Classify each piece of an outline: face (radial), cylinder, chamfer, taper or arc. */
function segments(pts: Pt[], arcs: (number | null)[] = []): Seg[] {
  const out: Seg[] = [];
  for (let i = 1; i < pts.length; i++) {
    const a = pts[i - 1];
    const b = pts[i];
    const dp = Math.abs(b[0] - a[0]);
    const dr = Math.abs(b[1] - a[1]);
    if (dp < 1e-6 && dr < 1e-6) continue;
    const arc = arcs[i] ?? null;
    let kind: Seg['kind'];
    if (arc !== null) kind = 'arc';
    else if (dp < 1e-6) kind = 'face';
    else if (dr < 1e-6) kind = 'cyl';
    else kind = dp <= 5 && dr <= 5 ? 'chamfer' : 'taper';
    out.push({ a, b, kind, radius: arc });
  }
  return out;
}

interface Box {
  x: number;
  y: number;
  w: number;
  h: number;
}
const hits = (a: Box, b: Box) =>
  a.x < b.x + b.w + 3 && b.x < a.x + a.w + 3 && a.y < b.y + b.h + 2 && b.y < a.y + a.h + 2;
const textW = (t: string, size: number) => t.length * size * 0.6;

export default function DimensionedDrawing({
  model,
  highlight,
}: {
  model: PartModel;
  highlight: [number, number] | null;
}) {
  const [pins, setPins] = useState<Set<number>>(new Set());
  const { outer, inner, threads } = model;
  const geo = useMemo(() => {
    if (outer.length < 2) return null;
    const L = Math.max(...outer.map((o) => o[0]));
    const R = Math.max(...outer.map((o) => o[1]), 1);
    const segs = segments(outer, model.outerArcs);
    const holes = inner.some(([, r]) => r > 1e-6);
    const iSegs = holes ? segments(inner) : [];
    return { L, R, segs, iSegs, holes };
  }, [outer, inner, model.outerArcs]);
  if (!geo) return null;
  const { L, R, segs, iSegs, holes } = geo;

  const s = Math.min((W - 2 * PAD) / L, 300 / (2 * R));
  const x0 = PAD + (W - 2 * PAD - L * s) / 2;
  const x = (p: number) => x0 + p * s; // front face (Z0) on the left

  // --- corners, and the strips their pinned coordinate boxes go in
  const corners = outer
    .map(([p, r], i) => ({ i, p, r }))
    .filter((c, k, a) => k === 0 || Math.abs(c.p - a[k - 1].p) > 1e-6 || Math.abs(c.r - a[k - 1].r) > 1e-6);
  const BW = 100;
  const BH = 44;
  type Slot = { c: (typeof corners)[number]; bx: number; row: number };
  const stripTop: Slot[] = [];
  const stripBottom: Slot[] = [];
  corners
    .filter((c) => pins.has(c.i))
    .forEach((c, k) => {
      const list = k % 2 ? stripBottom : stripTop;
      let row = 0;
      let bx = Math.min(W - BW - 4, Math.max(4, x(c.p) - BW / 2));
      for (let guard = 0; guard < 40; guard++) {
        const clash = list.filter((o) => o.row === row && Math.abs(o.bx - bx) < BW + 6);
        if (!clash.length) break;
        const right = Math.max(...clash.map((o) => o.bx)) + BW + 6;
        if (right + BW <= W - 4) bx = right;
        else {
          row++;
          bx = Math.min(W - BW - 4, Math.max(4, x(c.p) - BW / 2));
        }
      }
      list.push({ c, bx, row });
    });
  const rowsTop = stripTop.length ? Math.max(...stripTop.map((o) => o.row)) + 1 : 0;
  const rowsBottom = stripBottom.length ? Math.max(...stripBottom.map((o) => o.row)) + 1 : 0;

  // --- baseline stations: every corner of the outside, the bores and the threads, from Z0
  const stations = new Map<string, number>();
  const addSt = (p: number) => {
    if (p > 1e-6) stations.set(p.toFixed(3), p);
  };
  outer.forEach(([p]) => addSt(p));
  if (holes)
    inner.forEach(([p, r], k) => {
      if (r > 1e-6 || (inner[k - 1]?.[1] ?? 0) > 1e-6) addSt(p);
    });
  threads.forEach((t) => {
    addSt(t.p0);
    addSt(t.p1);
  });
  const st = [...stations.values()].sort((a, b) => a - b);

  // vertical budget
  const ROW = 24;
  const top = 92 + rowsTop * (BH + 8);
  const cy = top + R * s;
  const y = (r: number) => cy - r * s;
  const base0 = y(-R) + 34;
  const H = Math.round(base0 + st.length * ROW + 16 + rowsBottom * (BH + 8));
  const P = (p: number, r: number) => `${x(p).toFixed(1)},${y(r).toFixed(1)}`;

  const taken: Box[] = [];

  // --- diameters: an arrow across each step, the size beside it
  const dias: {
    x: number;
    y0: number;
    y1: number;
    text: string;
    ty: number;
    color: string;
    dashed: boolean;
  }[] = [];
  const place = (xa: number, text: string, prefer: number) => {
    const w = textW(text, 12);
    for (const dy of [0, 16, -16, 32, -32, 48]) {
      const b = { x: xa + 4, y: prefer + dy - 8, w, h: 14 };
      if (!taken.some((t) => hits(t, b))) {
        taken.push(b);
        return prefer + dy;
      }
    }
    return prefer;
  };
  const bores = iSegs.filter((g) => g.kind === 'cyl' && g.a[1] > 1e-6);
  const boreX = bores.map((g) => x((g.a[0] + g.b[0]) / 2));
  for (const g of bores) {
    const xm = x((g.a[0] + g.b[0]) / 2);
    const text = `Ø${f3(2 * g.a[1])}`;
    dias.push({
      x: xm,
      y0: y(g.a[1]),
      y1: y(-g.a[1]),
      text,
      ty: place(xm, text, cy + 18),
      color: HOLE,
      dashed: true,
    });
  }
  const seen = new Set<string>();
  for (const g of segs.filter((k) => k.kind === 'cyl').sort((a, b) => b.a[1] - a.a[1])) {
    const lo = Math.min(g.a[0], g.b[0]);
    const len = Math.abs(g.b[0] - g.a[0]);
    const used = [...boreX, ...dias.map((d) => d.x)];
    const p =
      [0.5, 0.3, 0.7, 0.15, 0.85]
        .map((f) => lo + len * f)
        .find((q) => used.every((u) => Math.abs(u - x(q)) > 26)) ?? lo + len / 2;
    const key = `${g.a[1].toFixed(3)}@${p.toFixed(1)}`;
    if (seen.has(key)) continue;
    seen.add(key);
    const text = `Ø${f3(2 * g.a[1])}`;
    dias.push({
      x: x(p),
      y0: y(g.a[1]),
      y1: y(-g.a[1]),
      text,
      ty: place(x(p), text, cy),
      color: DIM,
      dashed: false,
    });
  }

  // --- callouts above: chamfers, radii, tapers, threads, bores
  const notes: { ax: number; ay: number; text: string; color: string }[] = [];
  for (const g of segs) {
    const mp = (g.a[0] + g.b[0]) / 2;
    const mr = (g.a[1] + g.b[1]) / 2;
    const dp = Math.abs(g.b[0] - g.a[0]);
    const dr = Math.abs(g.b[1] - g.a[1]);
    const ang = Math.atan2(dr, dp);
    if (g.kind === 'chamfer')
      // "1 × 45°": the axial length and the angle to the axis, as drawings write it
      notes.push({ ax: x(mp), ay: y(mr), text: `${nice(dp)} × ${deg(ang)}°`, color: NOTE });
    else if (g.kind === 'taper')
      notes.push({ ax: x(mp), ay: y(mr), text: `${deg(ang)}° (incl. ${deg(2 * ang)}°)`, color: NOTE });
    else if (g.kind === 'arc' && g.radius !== null)
      notes.push({
        ax: x(Math.max(g.a[0], g.b[0])),
        ay: y(Math.min(g.a[1], g.b[1])),
        text: `R${nice(g.radius)}`,
        color: NOTE,
      });
  }
  for (const t of threads)
    notes.push({
      ax: x((t.p0 + t.p1) / 2),
      ay: y(t.internal ? t.minor / 2 : t.major / 2),
      text: `${t.label} × ${nice(t.p1 - t.p0)}`,
      color: NOTE,
    });
  for (const g of bores) {
    const p0 = Math.min(g.a[0], g.b[0]);
    const p1 = Math.max(g.a[0], g.b[0]);
    const back = p1 >= L - 1e-6;
    const depth = back ? L - p0 : p0 <= 1e-6 ? p1 : null;
    if (depth !== null)
      notes.push({
        ax: x(p0 + (p1 - p0) * 0.7),
        ay: y(g.a[1]),
        text: `Ø${nice(2 * g.a[1])} × ${nice(depth)} deep (${back ? 'back' : 'front'} face)`,
        color: HOLE,
      });
  }
  const noteBoxes = notes
    .sort((a, b) => a.ax - b.ax)
    .map((n) => {
      const w = textW(n.text, 12);
      const bx = Math.min(W - w - 4, Math.max(4, n.ax - w / 2));
      let by = top - 40;
      for (let k = 0; k < 4; k++) {
        const b = { x: bx, y: by, w, h: 14 };
        if (!taken.some((t) => hits(t, b))) break;
        by -= 20;
      }
      taken.push({ x: bx, y: by, w, h: 14 });
      return { ...n, bx, by, w };
    });

  const toggle = (i: number) =>
    setPins((cur) => {
      const n = new Set(cur);
      if (n.has(i)) n.delete(i);
      else n.add(i);
      return n;
    });
  const allPinned = corners.length > 0 && corners.every((c) => pins.has(c.i));
  const hx0 = highlight ? x(highlight[0]) : 0;
  const hx1 = highlight ? x(highlight[1]) : 0;
  const arrow = 'url(#dd-arrow)';
  const halo = {
    paintOrder: 'stroke' as const,
    stroke: '#ffffff',
    strokeWidth: 3,
    strokeLinejoin: 'round' as const,
  };
  const r0 = outer[0][1];
  const rL = outer[outer.length - 1][1];

  return (
    <div>
      <div className="mb-1 flex flex-wrap items-center justify-between gap-2 px-1 text-xs text-slate-600">
        <span>Z0 = front face (left) · lengths from Z0 · Ø = diameter · mm</span>
        <button
          type="button"
          className="font-medium text-brand-700 hover:underline"
          onClick={() => setPins(allPinned ? new Set() : new Set(corners.map((c) => c.i)))}
        >
          {allPinned ? 'Hide coordinates' : 'Show coordinates'}
        </button>
      </div>
      <div className="rounded-2xl border border-slate-300 bg-white p-2">
        <svg
          viewBox={`0 0 ${W} ${H}`}
          className="h-auto w-full select-none"
          role="img"
          aria-label="Dimensioned drawing of the part"
          fontFamily={MONO}
        >
          <defs>
            <marker
              id="dd-arrow"
              viewBox="0 0 10 10"
              refX="9.5"
              refY="5"
              markerWidth="6"
              markerHeight="6"
              orient="auto-start-reverse"
            >
              <path d="M0,1.5 L10,5 L0,8.5 z" fill={DIM} />
            </marker>
          </defs>
          {/* centre line */}
          <line
            x1={x(0) - 40}
            x2={x(L) + 40}
            y1={cy}
            y2={cy}
            stroke="#94a3b8"
            strokeDasharray="16 4 3 4"
            strokeWidth={0.8}
          />
          {/* the part: filled, upper outline bold, lower light */}
          <polygon
            points={[
              ...outer.map(([p, r]) => P(p, r)),
              ...[...outer].reverse().map(([p, r]) => P(p, -r)),
            ].join(' ')}
            fill="#e2e8f0"
            stroke="none"
          />
          <polyline
            points={outer.map(([p, r]) => P(p, -r)).join(' ')}
            fill="none"
            stroke="#94a3b8"
            strokeWidth={1.2}
          />
          <polyline
            points={outer.map(([p, r]) => P(p, r)).join(' ')}
            fill="none"
            stroke={INK}
            strokeWidth={2.2}
            strokeLinejoin="round"
          />
          <line x1={x(0)} x2={x(0)} y1={y(r0)} y2={y(-r0)} stroke={INK} strokeWidth={2.2} />
          <line x1={x(L)} x2={x(L)} y1={y(rL)} y2={y(-rL)} stroke={INK} strokeWidth={2.2} />
          {/* edges where the outline turns, across the part */}
          {segs
            .filter((g) => g.kind === 'chamfer' || g.kind === 'taper' || g.kind === 'arc')
            .flatMap((g) => [g.a, g.b])
            .map(([p, r], k) => (
              <line
                key={`e${k}`}
                x1={x(p)}
                x2={x(p)}
                y1={y(r)}
                y2={y(-r)}
                stroke="#cbd5e1"
                strokeWidth={0.7}
              />
            ))}
          {/* bores / recesses: hidden lines */}
          {holes &&
            [1, -1].flatMap((sg) =>
              inner.slice(1).map(([p, r], k) => {
                const [pa, ra] = inner[k];
                if (ra < 1e-6 && r < 1e-6) return null; // closed at the axis: no hole there
                return (
                  <line
                    key={`h${sg}${k}`}
                    x1={x(pa)}
                    x2={x(p)}
                    y1={y(sg * ra)}
                    y2={y(sg * r)}
                    stroke={HOLE}
                    strokeDasharray="6 3"
                    strokeWidth={1.1}
                  />
                );
              }),
            )}
          {/* threads: dashed root lines over the thread length */}
          {threads.map((t, k) => {
            const rr = (t.internal ? t.major : t.minor) / 2;
            return (
              <g key={`t${k}`}>
                {[1, -1].map((sg) => (
                  <line
                    key={sg}
                    x1={x(t.p0)}
                    x2={x(t.p1)}
                    y1={y(sg * rr)}
                    y2={y(sg * rr)}
                    stroke={NOTE}
                    strokeWidth={1.1}
                    strokeDasharray="6 3"
                  />
                ))}
                <line
                  x1={x(t.p1)}
                  x2={x(t.p1)}
                  y1={y(t.major / 2)}
                  y2={y(-t.major / 2)}
                  stroke={NOTE}
                  strokeWidth={0.8}
                />
              </g>
            );
          })}
          {/* selection */}
          {highlight &&
            (Math.abs(hx1 - hx0) > 1.5 ? (
              <rect
                x={Math.min(hx0, hx1)}
                y={y(R) - 6}
                width={Math.abs(hx1 - hx0)}
                height={2 * R * s + 12}
                rx={3}
                fill="rgb(14 165 233 / 0.15)"
                stroke="#0284c7"
                strokeWidth={1.2}
              />
            ) : (
              <line x1={hx0} x2={hx0} y1={y(R) - 6} y2={y(-R) + 6} stroke="#0284c7" strokeWidth={2.5} />
            ))}
          {/* diameters */}
          {dias.map((d, k) => (
            <g key={`d${k}`} fontSize={12}>
              <line
                x1={d.x}
                x2={d.x}
                y1={d.y0 + 1}
                y2={d.y1 - 1}
                stroke={d.color}
                strokeWidth={0.9}
                strokeDasharray={d.dashed ? '4 2' : undefined}
                markerStart={arrow}
                markerEnd={arrow}
              />
              <text
                x={d.x + 4}
                y={d.ty}
                dominantBaseline="central"
                fill={d.color === DIM ? '#0f172a' : d.color}
                {...halo}
              >
                {d.text}
              </text>
            </g>
          ))}
          {/* callouts with leaders */}
          {noteBoxes.map((n, k) => (
            <g key={`n${k}`} fontSize={12}>
              <line x1={n.ax} x2={n.ax} y1={n.by + 16} y2={n.ay} stroke={n.color} strokeWidth={0.8} />
              <circle cx={n.ax} cy={n.ay} r={3} fill={n.color} />
              <text
                x={n.bx + n.w / 2}
                y={n.by + 11}
                textAnchor="middle"
                fill={n.color}
                fontWeight={600}
                {...halo}
              >
                {n.text}
              </text>
            </g>
          ))}
          {/* baseline dimensions from Z0, stacked */}
          <line
            x1={x(0)}
            x2={x(0)}
            y1={y(-r0) + 3}
            y2={base0 + st.length * ROW - ROW + 6}
            stroke={DIM}
            strokeWidth={0.7}
          />
          {st.map((p, k) => {
            const yy = base0 + k * ROW;
            const text = f3(p);
            const wide = x(p) - x(0) > textW(text, 12) + 8;
            return (
              <g key={`s${k}`} fontSize={12}>
                <line x1={x(p)} x2={x(p)} y1={cy + 4} y2={yy + 6} stroke="#94a3b8" strokeWidth={0.6} />
                <line x1={x(0)} x2={x(p)} y1={yy} y2={yy} stroke={DIM} strokeWidth={0.9} markerEnd={arrow} />
                <text
                  x={wide ? (x(0) + x(p)) / 2 : x(p) + 6}
                  y={yy - 4}
                  textAnchor={wide ? 'middle' : 'start'}
                  fill="#0f172a"
                  fontWeight={k === st.length - 1 ? 700 : 400}
                  {...halo}
                >
                  {text}
                </text>
              </g>
            );
          })}
          {/* corner points and pinned coordinates */}
          {corners.map((c) => (
            <circle
              key={`p${c.i}`}
              cx={x(c.p)}
              cy={y(c.r)}
              r={pins.has(c.i) ? 4 : 2.5}
              fill={pins.has(c.i) ? '#0284c7' : '#ffffff'}
              stroke="#0284c7"
              strokeWidth={1.1}
              className="cursor-pointer"
              onClick={() => toggle(c.i)}
            >
              <title>{`Z ${f3(-c.p)}  X Ø${f3(2 * c.r)}  (click to pin)`}</title>
            </circle>
          ))}
          {[
            ...stripTop.map((o) => ({ ...o, up: true })),
            ...stripBottom.map((o) => ({ ...o, up: false })),
          ].map(({ c, bx, row, up }) => {
            const lines = [`Z= ${f3(-c.p)}`, `X= Ø${f3(2 * c.r)}`, `R= ${f3(c.r)}`];
            const by = up ? 4 + row * (BH + 8) : base0 + st.length * ROW + 8 + row * (BH + 8);
            return (
              <g key={`q${c.i}`} fontSize={11}>
                <line
                  x1={x(c.p)}
                  y1={y(c.r)}
                  x2={bx + BW / 2}
                  y2={up ? by + BH : by}
                  stroke="#0284c7"
                  strokeWidth={0.7}
                />
                <rect
                  x={bx}
                  y={by}
                  width={BW}
                  height={BH}
                  rx={2}
                  fill="#ffffff"
                  stroke="#334155"
                  strokeWidth={0.8}
                />
                {lines.map((t, j) => (
                  <text key={j} x={bx + 5} y={by + 13 + j * 13} fill="#0f172a">
                    {t}
                  </text>
                ))}
              </g>
            );
          })}
        </svg>
      </div>
    </div>
  );
}
