import { lazy, Suspense, useMemo, useState } from 'react';
import { api } from '../api/client';
import GcodeView from '../components/GcodeView';
import { ErrorBox, Notice } from '../components/ui';
import type { DrillMove } from '../components/DrillSim3D';

const DrillSim3D = lazy(() => import('../components/DrillSim3D'));

type Kind = 'drill' | 'tap' | 'ream';
interface Row {
  x: string;
  y: string;
  kind: Kind;
  size: string; // diameter, or M8 / M10x1.25 for a tap
  depth: string;
  through: boolean;
}
interface Op {
  tool: string;
  name: string;
  rpm: number;
  feed: number;
  holes: number[];
  summary: string;
}
interface Answer {
  text: string | null;
  problems: string[];
  notes: string[];
  operations: Op[];
  moves: DrillMove[];
}

const MATERIALS: [string, string][] = [
  ['steel', 'Steel (EN8, MS)'],
  ['stainless', 'Stainless steel'],
  ['cast_iron', 'Cast iron'],
  ['aluminium', 'Aluminium'],
  ['brass', 'Brass / bronze'],
];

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
};
const tapPitch = (size: string): number | null => {
  const m = /^M(\d+(?:\.\d+)?)(?:X(\d+(?:\.\d+)?))?$/i.exec(size.replace(/\s/g, ''));
  if (!m) return null;
  return m[2] ? Number(m[2]) : (COARSE[Math.round(Number(m[1]))] ?? null);
};
const tapDia = (size: string): number => Number(/^M(\d+(?:\.\d+)?)/i.exec(size.trim())?.[1] ?? 0);

const blank = (): Row => ({ x: '', y: '', kind: 'drill', size: '', depth: '', through: true });
const round3 = (v: number) => Math.round(v * 1000) / 1000;

export default function Drilling() {
  const [part, setPart] = useState('');
  const [title, setTitle] = useState('');
  const [onum, setOnum] = useState('2001');
  const [material, setMaterial] = useState('steel');
  const [sx, setSx] = useState('100');
  const [sy, setSy] = useState('60');
  const [sz, setSz] = useState('20');
  const [origin, setOrigin] = useState<'corner' | 'centre'>('corner');
  const [rows, setRows] = useState<Row[]>([
    { x: '15', y: '15', kind: 'drill', size: '8', depth: '', through: true },
    { x: '85', y: '15', kind: 'drill', size: '8', depth: '', through: true },
    { x: '50', y: '30', kind: 'tap', size: 'M10', depth: '15', through: false },
  ]);
  const [spindleMax, setSpindleMax] = useState('6000');
  const [clamps, setClamps] = useState(false);
  const [spot, setSpot] = useState(true);
  const [answer, setAnswer] = useState<Answer | null>(null);
  // what the shown program was made from (edits after that do not move the simulation)
  const [gen, setGen] = useState<{
    stock: { x: number; y: number; z: number };
    origin: 'corner' | 'centre';
    rows: Row[];
  } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // pattern helpers
  const [pat, setPat] = useState<'circle' | 'grid'>('circle');
  const [pc, setPc] = useState({
    cx: '50',
    cy: '30',
    pcd: '40',
    n: '6',
    a0: '0',
    nx: '3',
    ny: '2',
    dx: '20',
    dy: '20',
  });
  const [patSize, setPatSize] = useState('6');
  const [patKind, setPatKind] = useState<Kind>('drill');

  const set = (i: number, patch: Partial<Row>) =>
    setRows(rows.map((r, k) => (k === i ? { ...r, ...patch } : r)));

  function addPattern() {
    const pts: [number, number][] = [];
    if (pat === 'circle') {
      const n = Math.max(1, Math.round(Number(pc.n)));
      for (let k = 0; k < n; k++) {
        const a = ((Number(pc.a0) + (360 * k) / n) * Math.PI) / 180;
        pts.push([
          Number(pc.cx) + (Number(pc.pcd) / 2) * Math.cos(a),
          Number(pc.cy) + (Number(pc.pcd) / 2) * Math.sin(a),
        ]);
      }
    } else {
      for (let j = 0; j < Math.max(1, Number(pc.ny)); j++)
        for (let i = 0; i < Math.max(1, Number(pc.nx)); i++)
          pts.push([Number(pc.cx) + i * Number(pc.dx), Number(pc.cy) + j * Number(pc.dy)]);
    }
    setRows([
      ...rows,
      ...pts.map(([x, y]) => ({
        x: String(round3(x)),
        y: String(round3(y)),
        kind: patKind,
        size: patSize,
        depth: '',
        through: true,
      })),
    ]);
  }

  async function generate() {
    setBusy(true);
    setError(null);
    try {
      const body = {
        part_number: part,
        title,
        program_number: Number(onum) || null,
        stock: { x: Number(sx), y: Number(sy), z: Number(sz) },
        origin,
        holes: rows.map((r) => ({
          x: r.x === '' ? null : Number(r.x),
          y: r.y === '' ? null : Number(r.y),
          kind: r.kind,
          size: r.size,
          depth: r.through || r.depth === '' ? null : Number(r.depth),
          through: r.through,
        })),
        settings: { material, spindle_max: Number(spindleMax) || 6000, clamps_on_top: clamps, spot },
      };
      const res = await api.post<Answer>('/milling/drill', body);
      setGen({ stock: { x: Number(sx) || 1, y: Number(sy) || 1, z: Number(sz) || 1 }, origin, rows });
      setAnswer(res);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const simHoles = useMemo(
    () =>
      (gen?.rows ?? []).map((r, i) => ({
        n: i + 1,
        x: Number(r.x),
        y: Number(r.y),
        pitch: r.kind === 'tap' ? tapPitch(r.size) : null,
      })),
    [gen],
  );
  const download = () => {
    if (!answer?.text) return;
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([answer.text.replace(/\n/g, '\r\n')], { type: 'text/plain' }));
    a.download = `O${(onum || '2001').padStart(4, '0')}.nc`;
    a.click();
    URL.revokeObjectURL(a.href);
  };

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-xl font-semibold">Drilling — FANUC 0i-MF machining centre</h1>
        <p className="text-sm text-gray-600">
          Enter the stock and the holes. The program spot-drills every hole, drills it (G81, or G83 peck for
          deep holes), reams (G85) and rigid-taps (M29 + G84), with the 0i-MF rules for tool change, length
          offset and return levels.
        </p>
      </div>

      <section className="card space-y-3 p-4">
        <h2 className="font-semibold">Part and stock</h2>
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <label className="text-sm">
            Part number
            <input className="input mt-1 w-full" value={part} onChange={(e) => setPart(e.target.value)} />
          </label>
          <label className="text-sm">
            Description
            <input className="input mt-1 w-full" value={title} onChange={(e) => setTitle(e.target.value)} />
          </label>
          <label className="text-sm">
            Program number (O)
            <input
              className="input mt-1 w-full"
              value={onum}
              inputMode="numeric"
              onChange={(e) => setOnum(e.target.value)}
            />
          </label>
          <label className="text-sm">
            Material
            <select
              className="input mt-1 w-full"
              value={material}
              onChange={(e) => setMaterial(e.target.value)}
            >
              {MATERIALS.map(([k, l]) => (
                <option key={k} value={k}>
                  {l}
                </option>
              ))}
            </select>
          </label>
          <label className="text-sm">
            Stock X (length) mm
            <input
              className="input mt-1 w-full"
              value={sx}
              inputMode="decimal"
              onChange={(e) => setSx(e.target.value)}
            />
          </label>
          <label className="text-sm">
            Stock Y (width) mm
            <input
              className="input mt-1 w-full"
              value={sy}
              inputMode="decimal"
              onChange={(e) => setSy(e.target.value)}
            />
          </label>
          <label className="text-sm">
            Thickness Z mm
            <input
              className="input mt-1 w-full"
              value={sz}
              inputMode="decimal"
              onChange={(e) => setSz(e.target.value)}
            />
          </label>
          <label className="text-sm">
            X0 Y0 (G54) at
            <select
              className="input mt-1 w-full"
              value={origin}
              onChange={(e) => setOrigin(e.target.value as 'corner' | 'centre')}
            >
              <option value="corner">Front left corner</option>
              <option value="centre">Centre of the stock</option>
            </select>
          </label>
        </div>
      </section>

      <section className="card space-y-3 p-4">
        <h2 className="font-semibold">Holes</h2>
        <div className="overflow-x-auto">
          <table className="table">
            <thead>
              <tr>
                <th>#</th>
                <th>X</th>
                <th>Y</th>
                <th>Type</th>
                <th>Size (Ø or M8)</th>
                <th>Through</th>
                <th>Depth</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {rows.map((r, i) => (
                <tr key={i}>
                  <td>{i + 1}</td>
                  <td>
                    <input
                      aria-label={`Hole ${i + 1} X`}
                      className="input w-20"
                      value={r.x}
                      inputMode="decimal"
                      onChange={(e) => set(i, { x: e.target.value })}
                    />
                  </td>
                  <td>
                    <input
                      aria-label={`Hole ${i + 1} Y`}
                      className="input w-20"
                      value={r.y}
                      inputMode="decimal"
                      onChange={(e) => set(i, { y: e.target.value })}
                    />
                  </td>
                  <td>
                    <select
                      aria-label={`Hole ${i + 1} type`}
                      className="input"
                      value={r.kind}
                      onChange={(e) => set(i, { kind: e.target.value as Kind })}
                    >
                      <option value="drill">Drill</option>
                      <option value="ream">Ream (H7)</option>
                      <option value="tap">Tap</option>
                    </select>
                  </td>
                  <td>
                    <input
                      aria-label={`Hole ${i + 1} size`}
                      className="input w-24"
                      value={r.size}
                      placeholder={r.kind === 'tap' ? 'M8' : '8'}
                      onChange={(e) => set(i, { size: e.target.value })}
                    />
                  </td>
                  <td>
                    <input
                      aria-label={`Hole ${i + 1} through`}
                      type="checkbox"
                      checked={r.through}
                      onChange={(e) => set(i, { through: e.target.checked })}
                    />
                  </td>
                  <td>
                    <input
                      aria-label={`Hole ${i + 1} depth`}
                      className="input w-20"
                      value={r.through ? '' : r.depth}
                      disabled={r.through}
                      placeholder={r.through ? 'through' : r.kind === 'tap' ? 'thread' : 'full Ø'}
                      inputMode="decimal"
                      onChange={(e) => set(i, { depth: e.target.value })}
                    />
                  </td>
                  <td>
                    <button className="btn" onClick={() => setRows(rows.filter((_, k) => k !== i))}>
                      Remove
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div className="flex flex-wrap gap-2">
          <button className="btn" onClick={() => setRows([...rows, blank()])}>
            Add a hole
          </button>
          {rows.length > 0 && (
            <button className="btn" onClick={() => setRows([])}>
              Clear all
            </button>
          )}
        </div>
        <div className="rounded-md border border-gray-200 p-3">
          <div className="mb-2 flex flex-wrap items-center gap-3 text-sm">
            <span className="font-medium">Add a pattern:</span>
            <label>
              <input type="radio" checked={pat === 'circle'} onChange={() => setPat('circle')} /> Bolt circle
            </label>
            <label>
              <input type="radio" checked={pat === 'grid'} onChange={() => setPat('grid')} /> Grid
            </label>
          </div>
          <div className="flex flex-wrap items-end gap-2 text-sm">
            <label>
              {pat === 'circle' ? 'Centre X' : 'First X'}
              <input
                className="input ml-1 w-20"
                value={pc.cx}
                onChange={(e) => setPc({ ...pc, cx: e.target.value })}
              />
            </label>
            <label>
              {pat === 'circle' ? 'Centre Y' : 'First Y'}
              <input
                className="input ml-1 w-20"
                value={pc.cy}
                onChange={(e) => setPc({ ...pc, cy: e.target.value })}
              />
            </label>
            {pat === 'circle' ? (
              <>
                <label>
                  PCD
                  <input
                    className="input ml-1 w-20"
                    value={pc.pcd}
                    onChange={(e) => setPc({ ...pc, pcd: e.target.value })}
                  />
                </label>
                <label>
                  Holes
                  <input
                    className="input ml-1 w-16"
                    value={pc.n}
                    onChange={(e) => setPc({ ...pc, n: e.target.value })}
                  />
                </label>
                <label>
                  Start angle°
                  <input
                    className="input ml-1 w-16"
                    value={pc.a0}
                    onChange={(e) => setPc({ ...pc, a0: e.target.value })}
                  />
                </label>
              </>
            ) : (
              <>
                <label>
                  Columns
                  <input
                    className="input ml-1 w-16"
                    value={pc.nx}
                    onChange={(e) => setPc({ ...pc, nx: e.target.value })}
                  />
                </label>
                <label>
                  Rows
                  <input
                    className="input ml-1 w-16"
                    value={pc.ny}
                    onChange={(e) => setPc({ ...pc, ny: e.target.value })}
                  />
                </label>
                <label>
                  Pitch X
                  <input
                    className="input ml-1 w-16"
                    value={pc.dx}
                    onChange={(e) => setPc({ ...pc, dx: e.target.value })}
                  />
                </label>
                <label>
                  Pitch Y
                  <input
                    className="input ml-1 w-16"
                    value={pc.dy}
                    onChange={(e) => setPc({ ...pc, dy: e.target.value })}
                  />
                </label>
              </>
            )}
            <label>
              Type
              <select
                className="input ml-1"
                value={patKind}
                onChange={(e) => setPatKind(e.target.value as Kind)}
              >
                <option value="drill">Drill</option>
                <option value="ream">Ream</option>
                <option value="tap">Tap</option>
              </select>
            </label>
            <label>
              Size
              <input
                className="input ml-1 w-20"
                value={patSize}
                onChange={(e) => setPatSize(e.target.value)}
              />
            </label>
            <button className="btn" onClick={addPattern}>
              Add holes
            </button>
          </div>
        </div>
      </section>

      <section className="card space-y-3 p-4">
        <h2 className="font-semibold">Machine (check these on the machine)</h2>
        <div className="flex flex-wrap items-center gap-4 text-sm">
          <label>
            Spindle max rpm
            <input
              className="input ml-1 w-24"
              value={spindleMax}
              inputMode="numeric"
              onChange={(e) => setSpindleMax(e.target.value)}
            />
          </label>
          <label>
            <input type="checkbox" checked={spot} onChange={(e) => setSpot(e.target.checked)} /> Spot drill
            every hole first
          </label>
          <label>
            <input type="checkbox" checked={clamps} onChange={(e) => setClamps(e.target.checked)} /> Clamps on
            top of the part (go up to Z50 between holes)
          </label>
        </div>
        <button className="btn-primary" disabled={busy} onClick={() => void generate()}>
          {busy ? 'Generating…' : 'Generate program'}
        </button>
      </section>

      <ErrorBox error={error} />
      {answer && answer.problems.length > 0 && (
        <Notice tone="warn">
          <p className="font-medium">The program was not made. Fix these:</p>
          <ul className="list-disc pl-5">
            {answer.problems.map((p) => (
              <li key={p}>{p}</li>
            ))}
          </ul>
        </Notice>
      )}
      {answer?.text && gen && (
        <>
          {answer.notes.length > 0 && (
            <Notice>
              <ul className="list-disc pl-5">
                {answer.notes.map((n) => (
                  <li key={n}>{n}</li>
                ))}
              </ul>
            </Notice>
          )}
          <section className="card space-y-3 p-4">
            <h2 className="font-semibold">Simulation</h2>
            <Suspense fallback={<p className="text-sm text-gray-600">Loading the 3D view…</p>}>
              <DrillSim3D stock={gen.stock} origin={gen.origin} holes={simHoles} moves={answer.moves} />
            </Suspense>
          </section>
          <section className="card space-y-2 p-4">
            <h2 className="font-semibold">Operations</h2>
            <table className="table">
              <thead>
                <tr>
                  <th>Tool</th>
                  <th>What</th>
                  <th>S rpm</th>
                  <th>F mm/min</th>
                  <th>Details</th>
                </tr>
              </thead>
              <tbody>
                {answer.operations.map((o) => (
                  <tr key={o.tool}>
                    <td>{o.tool}</td>
                    <td>{o.name}</td>
                    <td>{o.rpm}</td>
                    <td>{o.feed}</td>
                    <td className="text-sm">{o.summary}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </section>
          <section className="card space-y-2 p-4">
            <div className="flex items-center justify-between">
              <h2 className="font-semibold">Program</h2>
              <button className="btn" onClick={download}>
                Download .nc
              </button>
            </div>
            <GcodeView text={answer.text} label="Drilling program" />
          </section>
          <TopView stock={gen.stock} origin={gen.origin} rows={gen.rows} />
        </>
      )}
    </div>
  );
}

/** Plan view with hole numbers, to check positions against the drawing. */
function TopView({
  stock,
  origin,
  rows,
}: {
  stock: { x: number; y: number; z: number };
  origin: 'corner' | 'centre';
  rows: Row[];
}) {
  const W = 640;
  const pad = 30;
  const s = Math.min((W - 2 * pad) / stock.x, 360 / stock.y);
  const x0 = origin === 'centre' ? -stock.x / 2 : 0;
  const y0 = origin === 'centre' ? -stock.y / 2 : 0;
  const H = stock.y * s + 2 * pad;
  const X = (x: number) => pad + (x - x0) * s;
  const Y = (y: number) => H - pad - (y - y0) * s;
  return (
    <section className="card space-y-2 p-4">
      <h2 className="font-semibold">Top view (check the positions against the drawing)</h2>
      <svg
        viewBox={`0 0 ${W} ${H}`}
        className="w-full max-w-3xl"
        role="img"
        aria-label="Top view of the holes"
      >
        <rect x={pad} y={pad} width={stock.x * s} height={stock.y * s} fill="#e2e8f0" stroke="#334155" />
        <line x1={X(0) - 12} y1={Y(0)} x2={X(0) + 12} y2={Y(0)} stroke="#dc2626" />
        <line x1={X(0)} y1={Y(0) - 12} x2={X(0)} y2={Y(0) + 12} stroke="#dc2626" />
        <text x={X(0) + 4} y={Y(0) + 14} fontSize="10" fill="#dc2626">
          X0 Y0
        </text>
        {rows.map((r, i) => {
          const d = r.kind === 'tap' ? tapDia(r.size) : Number(r.size) || 0;
          return (
            <g key={i}>
              <circle
                cx={X(Number(r.x))}
                cy={Y(Number(r.y))}
                r={Math.max(2, (d / 2) * s)}
                fill={r.through ? '#ffffff' : '#94a3b8'}
                stroke="#1e293b"
                strokeDasharray={r.kind === 'tap' ? '3 2' : undefined}
              />
              <text x={X(Number(r.x)) + (d / 2) * s + 3} y={Y(Number(r.y)) - 3} fontSize="11" fill="#1e293b">
                {i + 1}
              </text>
            </g>
          );
        })}
      </svg>
      <p className="text-xs text-gray-600">White: through. Grey: blind. Dashed: tapped.</p>
    </section>
  );
}
