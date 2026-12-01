import * as THREE from 'three';
import type { SolidFeature } from '../api/types';
import { cutters, describeSolid } from '../lib/solidCuts';
import { cutSolid, sharpCorners } from '../lib/solidMesh';
import { SIM_CONFIG } from './config';
import type { Grid } from './grid';

/**
 * After the lathe: the features a turning lathe cannot make (holes off the centre line, flats,
 * slots...) are made on another machine (drill jig, VMC). The finished part is shown with them,
 * cut out of the turned part exactly as the simulation left it.
 */

/** The drawing's features that are not made on the lathe (the face groove is: G74). */
export function afterLathe(solid: SolidFeature[] | undefined): SolidFeature[] {
  return (solid ?? []).filter((f) => f.kind !== 'face_groove');
}

export function afterLatheText(solid: SolidFeature[]): string {
  return solid.map((f) => describeSolid(f)).join('; ');
}

/**
 * The turned part from the material grid as one closed solid, with the after-lathe features cut
 * out, in the grid's frame (x = part position p, radius in y/z). null when there is no part.
 */
export function finishedGeometry(g: Grid, solid: SolidFeature[]): THREE.BufferGeometry | null {
  const s = SIM_CONFIG.stock;
  const front = s.faceStockFront; // p of the finished front face (cutters measure from it)
  const outer: [number, number][] = []; // [y, r] in the cutters' frame
  const inner: [number, number][] = [];
  const { occ, nr, np, res } = g;
  for (let j = 0; j < np; j++) {
    let lo = -1;
    let hi = -1;
    for (let k = 0; k < nr; k++)
      if (occ[j * nr + k]) {
        if (lo < 0) lo = k;
        hi = k;
      }
    if (hi < 0) continue;
    const y0 = g.pAt(j) - res / 2 - front;
    const y1 = y0 + res;
    const ro = (hi + 1) * res;
    const ri = lo * res;
    const lastO = outer[outer.length - 1];
    if (lastO && Math.abs(lastO[1] - ro) < 1e-6 && Math.abs(lastO[0] - y0) < 1e-6) lastO[0] = y1;
    else outer.push([y0, ro], [y1, ro]);
    const lastI = inner[inner.length - 1];
    if (lastI && Math.abs(lastI[1] - ri) < 1e-6 && Math.abs(lastI[0] - y0) < 1e-6) lastI[0] = y1;
    else inner.push([y0, ri], [y1, ri]);
  }
  if (outer.length < 2) return null;
  const y0 = outer[0][0];
  const L = outer[outer.length - 1][0];
  const pts: THREE.Vector2[] = [new THREE.Vector2(Math.max(inner[0][1], 0.001), y0)];
  for (const [y, r] of outer) pts.push(new THREE.Vector2(r, y));
  for (let i = inner.length - 1; i >= 0; i--)
    pts.push(new THREE.Vector2(Math.max(inner[i][1], 0.001), inner[i][0]));
  const body = new THREE.LatheGeometry(sharpCorners(pts), 96);
  body.computeVertexNormals();
  const geo = cutSolid(body, cutters(solid, outer, L).cuts);
  if (geo !== body) body.dispose();
  // cutters' frame (axis +Y, angle 0 = up) -> grid frame (axis +X along p, up = +Y)
  geo.applyMatrix4(new THREE.Matrix4().set(0, 1, 0, front, 1, 0, 0, 0, 0, 0, -1, 0, 0, 0, 0, 1));
  geo.computeVertexNormals();
  return geo;
}
