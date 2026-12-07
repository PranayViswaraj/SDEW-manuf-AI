/**
 * A real screw thread as a mesh: the ISO metric profile (60° flanks, flat crest P/8, flat root
 * P/4) swept along a helix, so the thread winds round the part like the real one (right hand
 * unless told left), not a stack of rings. Used by the part's 3D view and the machine simulator.
 *
 * Coordinates are the turned-part ones used by THREE.LatheGeometry: y along the axis (p), the
 * radius in x/z, angle phi measured as LatheGeometry does (x = r·sin φ, z = r·cos φ), so the
 * mesh lines up with a lathe body built from the same outline.
 */
import * as THREE from 'three';

export interface HelixThread {
  /** axial extent (p from the front face) */
  p0: number;
  p1: number;
  /** major and root (minor) diameters */
  major: number;
  minor: number;
  pitch: number;
  internal: boolean;
  leftHand?: boolean;
  /** diameter the cutting has reached so far (part-cut thread): the groove is cut down to here
   *  only, the flanks above it as the insert leaves them. Omitted: the full thread. */
  cutTo?: number;
}

/** ISO basic profile height as a fraction (0 root .. 1 crest) at a point u (0..1) along one
 *  pitch, with the crest centred on u = 0. */
export function isoProfile(u: number): number {
  const t = ((u % 1) + 1) % 1;
  const d = Math.min(t, 1 - t); // 0 at the crest centre, 0.5 at the root centre
  const crest = 1 / 16; // half of the P/8 crest flat
  const root = 0.5 - 1 / 8; // the P/4 root flat
  if (d <= crest) return 1;
  if (d >= root) return 0;
  return 1 - (d - crest) / (root - crest);
}

/**
 * The thread surface between p0 and p1. envelope(p) clips it to the part's outline (a chamfer at
 * the start of the thread cuts the first turn short, as on the real part).
 */
export function helixThreadGeometry(
  t: HelixThread,
  envelope: (p: number) => number = () => Infinity,
  opts: {
    perPitch?: number;
    around?: number;
    /** 'lathe': y along the axis (LatheGeometry); 'x': x along the axis, (y, z) = r(cos, sin) */
    frame?: 'lathe' | 'x';
    /** angle range drawn (a cut-away view leaves a quarter open) */
    phiFrom?: number;
    phiTo?: number;
  } = {},
): THREE.BufferGeometry | null {
  const len = t.p1 - t.p0;
  if (!(len > 0) || !(t.pitch > 0) || !(t.major > t.minor)) return null;
  const perPitch = opts.perPitch ?? 28;
  const around = opts.around ?? 128;
  const nz = Math.min(4000, Math.ceil((len / t.pitch) * perPitch));
  const rMaj = t.major / 2;
  const rMin = t.minor / 2;
  const hand = t.leftHand ? -1 : 1;
  // how deep the groove is so far (external: the root moves in; internal: out)
  const rNow =
    t.cutTo === undefined
      ? t.internal
        ? rMaj
        : rMin
      : t.internal
        ? Math.min(rMaj, Math.max(rMin, t.cutTo / 2))
        : Math.max(rMin, Math.min(rMaj, t.cutTo / 2));
  const xFrame = opts.frame === 'x';
  const phiFrom = opts.phiFrom ?? 0;
  const phiTo = opts.phiTo ?? Math.PI * 2;
  // a point at radius r, angle phi, axial p in the chosen frame; both frames turn positively
  // about the axis as phi grows, so u below gives a right-hand helix
  const put = (arr: Float32Array | number[], at: number, r: number, phi: number, p: number) => {
    const vals = xFrame
      ? [p, r * Math.cos(phi), r * Math.sin(phi)]
      : [r * Math.sin(phi), p, r * Math.cos(phi)];
    if (Array.isArray(arr)) arr.push(...vals);
    else arr.set(vals, at);
  };
  const pos = new Float32Array((around + 1) * (nz + 1) * 3);
  let o = 0;
  for (let a = 0; a <= around; a++) {
    const phi = phiFrom + ((phiTo - phiFrom) * a) / around;
    for (let b = 0; b <= nz; b++) {
      const p = t.p0 + (len * b) / nz;
      // one lead per turn: the profile moves along the axis as the angle grows
      const u = (p - t.p0) / t.pitch - (hand * phi) / (Math.PI * 2);
      const f = isoProfile(u);
      let r: number;
      if (t.internal) r = Math.min(rMaj - (rMaj - rMin) * f, Math.max(rMin, rNow));
      else r = Math.min(Math.max(rMin + (rMaj - rMin) * f, rNow), Math.max(rMin, envelope(p)));
      put(pos, o, r, phi, p);
      o += 3;
    }
  }
  const idx: number[] = [];
  for (let a = 0; a < around; a++)
    for (let b = 0; b < nz; b++) {
      const i = a * (nz + 1) + b;
      const j = i + nz + 1;
      if (t.internal) idx.push(i, i + 1, j, i + 1, j + 1, j);
      else idx.push(i, j, i + 1, i + 1, j, j + 1);
    }
  // end caps: the thread's flanks cut off square at both ends (from the root to the profile)
  const base = (around + 1) * (nz + 1);
  const cap: number[] = [];
  const rRoot = t.internal ? rMaj : rMin;
  for (const b of [0, nz]) {
    for (let a = 0; a <= around; a++) {
      const phi = phiFrom + ((phiTo - phiFrom) * a) / around;
      put(cap, 0, rRoot, phi, t.p0 + (len * b) / nz);
    }
  }
  const all = new Float32Array(pos.length + cap.length);
  all.set(pos);
  all.set(cap, pos.length);
  [0, nz].forEach((b, e) => {
    for (let a = 0; a < around; a++) {
      const h0 = a * (nz + 1) + b;
      const h1 = (a + 1) * (nz + 1) + b;
      const r0 = base + e * (around + 1) + a;
      const r1 = r0 + 1;
      idx.push(h0, r0, h1, h1, r0, r1);
    }
  });
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.BufferAttribute(all, 3));
  g.setIndex(idx);
  g.computeVertexNormals();
  return g;
}
