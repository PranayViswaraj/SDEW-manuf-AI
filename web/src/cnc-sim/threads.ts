/**
 * Threads the program cuts (G76 / G32 passes), as helical zones on the part: where (part frame p),
 * pitch, root and crest diameters, inside or outside, and the turned outline before threading
 * (so the first turn is cut short by the chamfer, as on the real part). The cutting grid is
 * axisymmetric, so after each pass it holds that pass's depth; the scene lays the helix (ISO
 * profile) over it, cut as deep as the passes so far, so the thread forms pass by pass.
 */
import { toPart } from './grid';
import { F, MOVE_TYPE, STRIDE, type Job } from './job';

export interface ThreadZone {
  setup: number;
  /** sim time the threading op ends */
  t1: number;
  /** each pass along the thread: when it starts and ends, and the diameter it cuts to. The
   *  groove is shown as deep as the passes so far, so it is cut pass by pass like on the machine */
  passes: { t0: number; t1: number; x: number }[];
  p0: number;
  p1: number;
  major: number;
  minor: number;
  pitch: number;
  internal: boolean;
  /** radius of the turned outline before threading, sampled from p0 to p1 */
  envelope: (p: number) => number;
}

/** ISO metric thread depth on the radius: external 0.61343·P, internal 0.54127·P. */
const DEPTH_EXT = 0.61343;
const DEPTH_INT = 0.54127;

export function threadZones(job: Job): ThreadZone[] {
  const m = job.moves;
  const out: ThreadZone[] = [];
  for (const op of job.ops) {
    const idx: number[] = [];
    for (let i = op.firstMove; i <= op.lastMove; i++)
      if (m[i * STRIDE + F.type] === MOVE_TYPE.thread) idx.push(i);
    if (!idx.length) continue;
    const setup = job.setups[op.setup];
    if (!setup) continue;
    let zLo = Infinity;
    let zHi = -Infinity;
    let pitch = 0;
    const xs: number[] = [];
    const passes: { t0: number; t1: number; x: number }[] = [];
    for (const i of idx) {
      const o = i * STRIDE;
      const z0 = m[o + F.z0];
      const z1 = m[o + F.z1];
      if (Math.abs(z1 - z0) < 1e-6) continue; // only the passes along the thread
      zLo = Math.min(zLo, z0, z1);
      zHi = Math.max(zHi, z0, z1);
      if (m[o + F.feedRev] > 0) pitch = m[o + F.feedRev];
      xs.push(m[o + F.x1]);
      passes.push({ t0: m[o + F.t0], t1: m[o + F.t1], x: m[o + F.x1] });
    }
    if (!xs.length || !(pitch > 0) || !(zHi > zLo)) continue;
    // passes go deeper: outward for an inside thread, inward for an outside one
    const internal = xs[xs.length - 1] > xs[0];
    const deepest = internal ? Math.max(...xs) : Math.min(...xs);
    const major = internal ? deepest : deepest + 2 * DEPTH_EXT * pitch;
    const minor = internal ? deepest - 2 * DEPTH_INT * pitch : deepest;

    // the turned outline before threading: the deepest feed move (not threading, drilling or
    // facing) of the same setup that crosses each z, before this op
    const feeds: [number, number, number, number][] = [];
    for (let i = setup.firstMove; i < op.firstMove; i++) {
      const o = i * STRIDE;
      if (m[o + F.type] !== MOVE_TYPE.feed) continue;
      const z0 = m[o + F.z0];
      const z1 = m[o + F.z1];
      if (Math.abs(z1 - z0) < 1e-6) continue;
      feeds.push([z0, m[o + F.x0], z1, m[o + F.x1]]);
    }
    const turnedAt = (z: number): number => {
      let best = internal ? 0 : Infinity;
      for (const [z0, x0, z1, x1] of feeds) {
        if (z < Math.min(z0, z1) - 1e-6 || z > Math.max(z0, z1) + 1e-6) continue;
        const x = x0 + ((x1 - x0) * (z - z0)) / (z1 - z0);
        if (internal) {
          if (x <= major + 0.5) best = Math.max(best, x);
        } else if (x >= minor - 0.05) best = Math.min(best, x);
      }
      return best / 2;
    };
    // part frame
    const pa = toPart(setup, zHi);
    const pb = toPart(setup, zLo);
    const p0 = Math.min(pa, pb);
    const p1 = Math.max(pa, pb);
    // back to program Z (toPart has slope -1 in the first setup, +1 after turning around)
    const zOf = (p: number) => (setup.orient === 0 ? zHi + pa - p : zHi + p - pa);
    // material only: trim the run-in / run-out in the air
    const inMaterial = (p: number) => {
      const r = turnedAt(zOf(p));
      return Number.isFinite(r) && (internal ? r > 0 : r >= minor / 2 - 0.05);
    };
    let q0 = p0;
    let q1 = p1;
    const step = pitch / 8;
    while (q0 < q1 && !inMaterial(q0)) q0 += step;
    while (q1 > q0 && !inMaterial(q1)) q1 -= step;
    if (q1 - q0 < pitch) continue;
    out.push({
      setup: op.setup,
      t1: op.t1,
      passes,
      p0: q0,
      p1: q1,
      major,
      minor,
      pitch,
      internal,
      envelope: (p) => {
        const r = turnedAt(zOf(p));
        return Number.isFinite(r) ? r : major / 2;
      },
    });
  }
  return out;
}
