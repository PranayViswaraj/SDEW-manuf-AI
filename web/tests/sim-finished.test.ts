import { readFileSync } from 'node:fs';
import type { SolidFeature } from '../src/api/types';
import { afterLathe, afterLatheText, finishedGeometry } from '../src/cnc-sim/finished';
import { Grid } from '../src/cnc-sim/grid';
import { precompute } from '../src/cnc-sim/precompute';

const feature = (f: Partial<SolidFeature>): SolidFeature => ({
  kind: 'other',
  z: null,
  z_from: null,
  z_to: null,
  diameter: null,
  diameter_end: null,
  width: null,
  depth: null,
  radius: null,
  across_flats: null,
  pcd: null,
  angle: null,
  tilt: null,
  count: 1,
  through: false,
  end: null,
  evidence: '',
  ...f,
});

// 3 x Ø2 through the wall (Ø30 bore, Ø34.6 OD) on a Ø32.4 PCD: drilled after the lathe
const holes = feature({ kind: 'face_hole', diameter: 2, pcd: 32.4, count: 3, angle: 0, through: true });
const groove = feature({ kind: 'face_groove', diameter: 36, diameter_end: 32, depth: 1 });

describe('the finished part, after the lathe', () => {
  const text = readFileSync('tests/fixtures/sleeve_832100172_generated.nc', 'ascii');

  it('lists only what the lathe does not make', () => {
    expect(afterLathe([holes, groove])).toEqual([holes]);
    expect(afterLatheText([holes])).toMatch(/3 ?[x×]/i);
  });

  it('cuts the holes into the part exactly as the lathe left it', () => {
    const p = precompute(text, { mode: 'full', extras: false, stock: { diameter: 42, length: 22 } });
    const g = new Grid();
    g.restore(p.final);
    const plain = finishedGeometry(g, [])!;
    const drilled = finishedGeometry(g, [holes])!;
    expect(plain).not.toBeNull();
    const pos = drilled.getAttribute('position');
    // the wall of the hole at angle 0: 1 mm round the centre (y 16.2, z 0), through the part
    let wall = 0;
    for (let i = 0; i < pos.count; i++) {
      const d = Math.hypot(pos.getY(i) - 16.2, pos.getZ(i));
      if (Math.abs(d - 1) < 0.05) wall++;
    }
    expect(wall).toBeGreaterThan(20);
    expect(pos.count).toBeGreaterThan(plain.getAttribute('position').count);
    // the part's length along the axis (x = p) is the parted-off part, not the bar
    drilled.computeBoundingBox();
    const box = drilled.boundingBox!;
    expect(box.max.x - box.min.x).toBeCloseTo(22, 1);
  });
});
