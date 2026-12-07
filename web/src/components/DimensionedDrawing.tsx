/**
 * The part as a dimensioned drawing, like a CAD measurement: half section (upper half cut open and
 * hatched, lower half the outside with hidden edges dashed), every diameter on its step, the chain
 * of step lengths and the overall length underneath, chamfers / radii / tapers with their angles,
 * threads as dashed root lines with their callout, and the coordinates of any corner on click
 * (Z from the front face, negative toward the chuck as on the lathe; X as a diameter).
 *
 * Everything is measured from the part model itself (the outline the 3D view and the program use),
 * so what is labelled is exactly what is drawn. The front face (Z0) is on the right, the chuck
 * side on the left, as the part sits on the lathe.
 */
import { useMemo, useState } from 'react';
import type { PartModel } from '../lib/partModel';

const W = 1000;
const PAD_X = 70;
const f3 = (v: number) => v.toFixed(3);
const deg = (v: number) => {
  const r = Math.round(v * 100) / 100;
  return `${Number.isInteger(r) ? r : r.toFixed(2)}°`;
};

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
  a.x < b.x + b.w + 2 && b.x < a.x + a.w + 2 && a.y < b.y + b.h + 2 && b.y < a.y + a.h + 2;
const textW = (t: string, size: number) => t.length * size * 0.58;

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
    const holes = inner.filter(([, r]) => r > 1e-6).length > 0;
    const iSegs = holes ? segments(inner) : [];
    return { L, R, segs, iSegs, holes };
  }, [outer, inner, model.outerArcs]);
  if (!geo) return null;
  const { L, R, segs, iSegs, holes } = geo;

  const s = Math.min((W - 2 * PAD_X) / L, 300 / (2 * R));
  const xr = (p: number) => W - PAD_X - (W - 2 * PAD_X - L * s) / 2 - p * s;

  // --- corners for coordinates (upper half), and the strips their pinned boxes go in
  const corners = outer
    .map(([p, r], i) => ({ i, p, r }))
    .filter((c, k, a) => k === 0 || Math.abs(c.p - a[k - 1].p) > 1e-6 || Math.abs(c.r - a[k - 1].r) > 1e-6);
  const BW = 100;
  const BH = 44;
  type Slot = { c: (typeof corners)[number]; bx: number; row: number };
  const stripTop: Slot[] = [];
  const stripBottom: Slot[] = [];
  const pinned = corners.filter((c) => pins.has(c.i)).sort((a, b) => xr(a.p) - xr(b.p) || a.r - b.r);
  pinned.forEach((c, k) => {
    const list = k % 2 ? stripBottom : stripTop;
    let row = 0;
    let bx = Math.min(W - BW - 4, Math.max(4, xr(c.p) - BW / 2));
    for (let guard = 0; guard < 40; guard++) {
      const clash = list.filter((o) => o.row === row && Math.abs(o.bx - bx) < BW + 6);
      if (!clash.length) break;
      const right = Math.max(...clash.map((o) => o.bx)) + BW + 6;
      if (right + BW <= W - 4) bx = right;
      else {
        row++;
        bx = Math.min(W - BW - 4, Math.max(4, xr(c.p) - BW / 2));
      }
    }
    list.push({ c, bx, row });
  });
  const rowsTop = stripTop.length ? Math.max(...stripTop.map((o) => o.row)) + 1 : 0;
  const rowsBottom = stripBottom.length ? Math.max(...stripBottom.map((o) => o.row)) + 1 : 0;

  // vertical budget: coordinate strip, labels above, the part, two dimension tiers below, strip
  const top = 112 + rowsTop * (BH + 8);
  const below = 92 + rowsBottom * (BH + 8);
  const H = Math.round(top + 2 * R * s + below);
  const cy = top + R * s;
  const x = xr; // front face on the right
  const y = (r: number) => cy - r * s;
  const P = (p: number, r: number) => `${x(p).toFixed(1)},${y(r).toFixed(1)}`;

  const taken: Box[] = [];
  const place = (b: Box, step: number, tries = 8): Box => {
    const c = { ...b };
    for (let k = 0; k < tries && taken.some((t) => hits(t, c)); k++) c.y += step;
    taken.push(c);
    return c;
  };

  // --- section (upper half) and outside view (lower half)
  const upperOuter = outer.map(([p, r]) => P(p, r));
  const upperInner = holes ? [...inner].reverse().map(([p, r]) => P(p, r)) : [P(L, 0), P(0, 0)];
  const lower = outer.map(([p, r]) => P(p, -r));

  // bore / recess diameters: a dimension line across the hole, the callout on a leader, and the
  // depth from the face it opens in as a dimension above the part
  const boreLabels: {
    x: number;
    y0: number;
    y1: number;
    text: string;
    dx0: number | null;
    dx1: number | null;
    depth: string | null;
    ax: number;
    ay: number;
  }[] = [];
  for (const g of iSegs.filter((k) => k.kind === 'cyl' && k.a[1] > 1e-6)) {
    const r = g.a[1];
    const p0 = Math.min(g.a[0], g.b[0]);
    const p1 = Math.max(g.a[0], g.b[0]);
    const fromBack = p1 >= L - 1e-6;
    const fromFront = p0 <= 1e-6;
    const depth = fromBack ? L - p0 : fromFront ? p1 : null;
    const face = fromBack ? 'back' : 'front';
    boreLabels.push({
      x: x(p0 + (p1 - p0) * 0.5),
      y0: y(r),
      y1: y(-r),
      text: `Ø${f3(2 * r)} bore${depth !== null ? ` · ${f3(depth)} deep from the ${face} face` : ''}`,
      dx0: depth !== null ? x(fromBack ? L : 0) : null,
      dx1: depth !== null ? x(fromBack ? L - depth : depth) : null,
      depth: depth !== null ? f3(depth) : null,
      ax: x(p0 + (p1 - p0) * 0.75),
      ay: y(r),
    });
  }
  const boreXs = boreLabels.map((b) => b.x);

  // --- diameter labels: one per cylinder (largest first wins space), on the step itself
  const diaLabels: {
    x: number;
    y0: number;
    y1: number;
    text: string;
    lx: number;
    ly: number;
    inside: boolean;
  }[] = [];
  const seenDia = new Set<string>();
  const cyls = segs.filter((g) => g.kind === 'cyl').sort((a, b) => b.a[1] - a.a[1]);
  for (const g of cyls) {
    const r = g.a[1];
    // on the step, clear of the bore dimension lines and of the other diameters
    const lo = Math.min(g.a[0], g.b[0]);
    const len = Math.abs(g.b[0] - g.a[0]);
    const used = [...boreXs, ...diaLabels.map((d) => d.x)];
    const p =
      [0.5, 0.3, 0.7, 0.18, 0.82]
        .map((f) => lo + len * f)
        .find((q) => used.every((u) => Math.abs(u - x(q)) > 30)) ?? lo + len / 2;
    const text = `Ø${f3(2 * r)}`;
    const key = `${text}@${p.toFixed(1)}`;
    if (seenDia.has(key)) continue;
    seenDia.add(key);
    const wpx = Math.abs(g.b[0] - g.a[0]) * s;
    const xm = x(p);
    const tall = 2 * r * s;
    const tw = textW(text, 12);
    // rotated along the dimension line when the step is wide and tall enough, else on a leader
    const inside = wpx >= 16 && tall >= tw + 10;
    const box = inside
      ? place({ x: xm - 16, y: cy - tw / 2, w: 14, h: tw }, 0, 1)
      : place({ x: xm - tw / 2, y: y(r) - 34, w: tw, h: 14 }, -16);
    diaLabels.push({ x: xm, y0: y(r), y1: y(-r), text, lx: box.x + box.w / 2, ly: box.y, inside });
  }
  // --- length chain: between shoulders (radial faces) and both ends; then overall
  const stations = new Set<number>([0, L]);
  for (const g of segs) if (g.kind === 'face') stations.add(Math.round(g.a[0] * 1000) / 1000);
  const st = [...stations].sort((a, b) => a - b);
  const chainY = y(-R) + 30;
  const overallY = y(-R) + 66;

  // --- corner treatments with leaders
  const notes: { ax: number; ay: number; text: string }[] = [];
  for (const g of segs) {
    const mp = (g.a[0] + g.b[0]) / 2;
    const mr = (g.a[1] + g.b[1]) / 2;
    const dp = Math.abs(g.b[0] - g.a[0]);
    const dr = Math.abs(g.b[1] - g.a[1]);
    if (g.kind === 'chamfer')
      notes.push({ ax: x(mp), ay: y(mr), text: `${f3(dp)} × ${deg((Math.atan2(dr, dp) * 180) / Math.PI)}` });
    else if (g.kind === 'taper')
      notes.push({
        ax: x(mp),
        ay: y(mr),
        text: `Taper Ø${f3(2 * g.a[1])}→Ø${f3(2 * g.b[1])}, ${deg((Math.atan2(dr, dp) * 180) / Math.PI)}/side, ${f3(dp)} long`,
      });
    else if (g.kind === 'arc' && g.radius !== null)
      notes.push({ ax: x(mp), ay: y(mr), text: `R${g.radius}` });
  }
  for (const b of boreLabels) notes.push({ ax: b.ax, ay: b.ay, text: b.text });
  for (const t of threads)
    notes.push({
      ax: x((t.p0 + t.p1) / 2),
      ay: y(t.internal ? t.minor / 2 : t.major / 2),
      text: `${t.label} · ${f3(t.p1 - t.p0)} long${t.internal ? ' (internal)' : ''}`,
    });
  const noteBoxes = notes.map((n) => {
    const tw = textW(n.text, 12);
    const bx = Math.min(W - tw - 6, Math.max(6, n.ax + 8));
    return { ...n, box: place({ x: bx, y: Math.min(n.ay - 44, top - 40), w: tw, h: 15 }, -17) };
  });

  const toggle = (i: number) =>
    setPins((cur) => {
      const n = new Set(cur);
      if (n.has(i)) n.delete(i);
      else n.add(i);
      return n;
    });
  const allPinned = corners.length > 0 && corners.every((c) => pins.has(c.i));

  const hx0 = highlight ? x(highlight[1]) : 0;
  const hx1 = highlight ? x(highlight[0]) : 0;
  const arrow = 'url(#dim-arrow)';

  return (
    <div>
      <div className="mb-1 flex flex-wrap items-center justify-between gap-2 px-1 text-xs text-slate-600">
        <span>
          Half section · Z0 = front face (right) · Z negative toward the chuck · X = diameter · all sizes in
          mm
        </span>
        <button
          type="button"
          className="font-medium text-brand-700 hover:underline"
          onClick={() => setPins(allPinned ? new Set() : new Set(corners.map((c) => c.i)))}
        >
          {allPinned ? 'Hide coordinates' : 'Show all coordinates'}
        </button>
      </div>
      <svg
        viewBox={`0 0 ${W} ${H}`}
        className="h-auto w-full select-none"
        role="img"
        aria-label="Dimensioned drawing of the part"
      >
        <defs>
          <pattern
            id="dim-hatch"
            width="7"
            height="7"
            patternUnits="userSpaceOnUse"
            patternTransform="rotate(45)"
          >
            <line x1="0" y1="0" x2="0" y2="7" stroke="#64748b" strokeWidth="0.9" />
          </pattern>
          <marker
            id="dim-arrow"
            viewBox="0 0 10 10"
            refX="9"
            refY="5"
            markerWidth="7"
            markerHeight="7"
            orient="auto-start-reverse"
          >
            <path d="M0,1 L10,5 L0,9 z" fill="#1e3a8a" />
          </marker>
          <linearGradient id="dim-steel" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0" stopColor="#f8fafc" />
            <stop offset="0.5" stopColor="#e2e8f0" />
            <stop offset="1" stopColor="#cbd5e1" />
          </linearGradient>
        </defs>
        <rect width={W} height={H} fill="#f4f8fc" />
        {/* centre line */}
        <line
          x1={x(L) - 24}
          x2={x(0) + 24}
          y1={cy}
          y2={cy}
          stroke="#64748b"
          strokeDasharray="18 4 3 4"
          strokeWidth={0.8}
        />

        {/* upper half: section, hatched material */}
        <polygon points={[...upperOuter, ...upperInner].join(' ')} fill="#e8eef5" stroke="none" />
        <polygon
          points={[...upperOuter, ...upperInner].join(' ')}
          fill="url(#dim-hatch)"
          stroke="#0f172a"
          strokeWidth={1.4}
        />
        {/* lower half: outside view */}
        <polygon
          points={[P(0, 0), ...lower, P(L, 0)].join(' ')}
          fill="url(#dim-steel)"
          stroke="#0f172a"
          strokeWidth={1.4}
        />
        {/* edges of the steps in the outside view */}
        {segs
          .filter((g) => g.kind !== 'cyl' && g.kind !== 'face')
          .flatMap((g) => [g.a, g.b])
          .map(([p, r], k) => (
            <line key={`e${k}`} x1={x(p)} x2={x(p)} y1={cy} y2={y(-r)} stroke="#475569" strokeWidth={0.6} />
          ))}
        {/* hidden bore in the outside view */}
        {holes && (
          <polyline
            points={inner.map(([p, r]) => P(p, -r)).join(' ')}
            fill="none"
            stroke="#334155"
            strokeDasharray="5 3"
            strokeWidth={1}
          />
        )}
        {/* threads: root lines dashed over the thread length, both halves */}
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
                  stroke="#b91c1c"
                  strokeWidth={1.1}
                  strokeDasharray="6 3"
                />
              ))}
              <line
                x1={x(t.p1)}
                x2={x(t.p1)}
                y1={y(t.major / 2)}
                y2={y(-t.major / 2)}
                stroke="#b91c1c"
                strokeWidth={0.9}
              />
            </g>
          );
        })}

        {/* highlight of the selected dimension / plan row */}
        {highlight &&
          (Math.abs(hx1 - hx0) > 1.5 ? (
            <rect
              x={Math.min(hx0, hx1)}
              y={y(R) - 8}
              width={Math.abs(hx1 - hx0)}
              height={2 * R * s + 16}
              rx={3}
              fill="rgb(14 165 233 / 0.16)"
              stroke="#0284c7"
              strokeWidth={1.2}
            />
          ) : (
            <line x1={hx0} x2={hx0} y1={y(R) - 8} y2={y(-R) + 8} stroke="#0284c7" strokeWidth={2.5} />
          ))}

        {/* diameters */}
        {diaLabels.map((d, k) => (
          <g key={`d${k}`} className="text-[12px]">
            <line
              x1={d.x}
              x2={d.x}
              y1={d.y0 + 1}
              y2={d.y1 - 1}
              stroke="#1e3a8a"
              strokeWidth={0.9}
              markerStart={arrow}
              markerEnd={arrow}
            />
            {d.inside ? (
              <text
                x={d.lx}
                y={cy}
                transform={`rotate(-90 ${d.lx} ${cy})`}
                textAnchor="middle"
                dominantBaseline="central"
                fill="#1e3a8a"
                fontWeight={600}
                paintOrder="stroke"
                stroke="#f4f8fc"
                strokeWidth={3}
              >
                {d.text}
              </text>
            ) : (
              <>
                <line x1={d.x} x2={d.lx} y1={d.y0} y2={d.ly + 14} stroke="#1e3a8a" strokeWidth={0.6} />
                <text
                  x={d.lx}
                  y={d.ly + 11}
                  textAnchor="middle"
                  fill="#1e3a8a"
                  fontWeight={600}
                  paintOrder="stroke"
                  stroke="#f4f8fc"
                  strokeWidth={3}
                >
                  {d.text}
                </text>
              </>
            )}
          </g>
        ))}
        {/* bores / recesses: across the hole, and the depth above the part */}
        {boreLabels.map((b, k) => (
          <g key={`b${k}`} className="text-[11px]">
            <line
              x1={b.x}
              x2={b.x}
              y1={b.y0 + 1}
              y2={b.y1 - 1}
              stroke="#7c2d12"
              strokeWidth={0.9}
              markerStart={arrow}
              markerEnd={arrow}
            />
            {b.dx0 !== null && b.dx1 !== null && (
              <>
                <line x1={b.dx1} x2={b.dx1} y1={b.y0} y2={y(R) - 18} stroke="#94a3b8" strokeWidth={0.6} />
                <line x1={b.dx0} x2={b.dx0} y1={y(R) - 4} y2={y(R) - 18} stroke="#94a3b8" strokeWidth={0.6} />
                <line
                  x1={Math.min(b.dx0, b.dx1)}
                  x2={Math.max(b.dx0, b.dx1)}
                  y1={y(R) - 13}
                  y2={y(R) - 13}
                  stroke="#7c2d12"
                  strokeWidth={0.9}
                  markerStart={arrow}
                  markerEnd={arrow}
                />
                <text
                  x={(b.dx0 + b.dx1) / 2}
                  y={y(R) - 17}
                  textAnchor="middle"
                  fill="#7c2d12"
                  fontWeight={600}
                >
                  {b.depth}
                </text>
              </>
            )}
          </g>
        ))}
        {/* chamfers, radii, tapers, threads */}
        {noteBoxes.map((n, k) => (
          <g key={`n${k}`} className="text-[12px]">
            <line x1={n.ax} y1={n.ay} x2={n.box.x - 2} y2={n.box.y + 10} stroke="#334155" strokeWidth={0.7} />
            <circle cx={n.ax} cy={n.ay} r={1.8} fill="#334155" />
            <text
              x={n.box.x}
              y={n.box.y + 11}
              fill="#0f172a"
              fontWeight={600}
              paintOrder="stroke"
              stroke="#f4f8fc"
              strokeWidth={3}
            >
              {n.text}
            </text>
          </g>
        ))}
        {/* length chain and overall length */}
        {st.map((p) => (
          <line
            key={`x${p}`}
            x1={x(p)}
            x2={x(p)}
            y1={y(-R) + 4}
            y2={overallY + 4}
            stroke="#94a3b8"
            strokeWidth={0.6}
          />
        ))}
        {st.slice(1).map((p1, k) => {
          const p0 = st[k];
          const xa = x(p1);
          const xb = x(p0);
          const text = f3(p1 - p0);
          const fits = xb - xa > textW(text, 11) + 10;
          return (
            <g key={`c${k}`} className="text-[11px]">
              <line
                x1={xa}
                x2={xb}
                y1={chainY}
                y2={chainY}
                stroke="#1e3a8a"
                strokeWidth={0.9}
                markerStart={arrow}
                markerEnd={arrow}
              />
              <text
                x={(xa + xb) / 2}
                y={fits ? chainY - 4 : chainY + (k % 2 ? 26 : 14)}
                textAnchor="middle"
                fill="#1e3a8a"
                fontWeight={600}
              >
                {text}
              </text>
            </g>
          );
        })}
        <g className="text-[12px]">
          <line
            x1={x(L)}
            x2={x(0)}
            y1={overallY}
            y2={overallY}
            stroke="#0f172a"
            strokeWidth={1}
            markerStart={arrow}
            markerEnd={arrow}
          />
          <text x={(x(L) + x(0)) / 2} y={overallY + 16} textAnchor="middle" fill="#0f172a" fontWeight={700}>
            Overall {f3(L)}
          </text>
        </g>
        {/* corner points and pinned coordinate boxes (image-2 style: Z and X of the point) */}
        {corners.map((c) => (
          <circle
            key={`p${c.i}`}
            cx={x(c.p)}
            cy={y(c.r)}
            r={pins.has(c.i) ? 4 : 3}
            fill={pins.has(c.i) ? '#0284c7' : '#ffffff'}
            stroke="#0284c7"
            strokeWidth={1.3}
            className="cursor-pointer"
            onClick={() => toggle(c.i)}
          >
            <title>{`Z ${f3(-c.p)}  X Ø${f3(2 * c.r)}  (click to pin)`}</title>
          </circle>
        ))}
        {[...stripTop.map((o) => ({ ...o, up: true })), ...stripBottom.map((o) => ({ ...o, up: false }))].map(
          ({ c, bx, row, up }) => {
            const lines = [`Z= ${f3(-c.p)}`, `X= Ø${f3(2 * c.r)}`, `R= ${f3(c.r)}`];
            const by = up ? 6 + row * (BH + 8) : overallY + 30 + row * (BH + 8);
            return (
              <g key={`q${c.i}`} className="text-[11px]">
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
                  <text
                    key={j}
                    x={bx + 5}
                    y={by + 13 + j * 13}
                    fill="#0f172a"
                    fontFamily="ui-monospace, monospace"
                  >
                    {t}
                  </text>
                ))}
              </g>
            );
          },
        )}
      </svg>
    </div>
  );
}
