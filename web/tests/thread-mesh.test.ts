import { describe, expect, it } from 'vitest';
import { helixThreadGeometry } from '../src/lib/threadMesh';

const radii = (cutTo?: number) => {
  const g = helixThreadGeometry(
    { p0: 0, p1: 18, major: 11.9, minor: 10.06, pitch: 1.5, internal: false, cutTo },
    undefined,
    { frame: 'x', around: 32 },
  );
  if (!g) throw new Error('no geometry');
  const pos = g.getAttribute('position');
  const rs: number[] = [];
  // the helix surface only (the end caps come after it)
  const n = (32 + 1) * (Math.ceil((18 / 1.5) * 28) + 1);
  for (let i = 0; i < n; i++) rs.push(Math.hypot(pos.getY(i), pos.getZ(i)));
  return { min: Math.min(...rs), max: Math.max(...rs) };
};

describe('helix thread', () => {
  it('is cut to the root after the last pass, crest at the major diameter', () => {
    const r = radii();
    expect(r.min).toBeCloseTo(10.06 / 2, 3);
    expect(r.max).toBeCloseTo(11.9 / 2, 3);
  });
  it('is only as deep as the passes so far while it is being cut', () => {
    const r = radii(11.2);
    expect(r.min).toBeCloseTo(11.2 / 2, 3);
    expect(r.max).toBeCloseTo(11.9 / 2, 3);
  });
});
