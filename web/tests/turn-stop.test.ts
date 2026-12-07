import { describe, expect, it } from 'vitest';
import { buildJob } from '../src/cnc-sim/job';
import { listSections } from '../src/sim/lathe/gcode';

// The generator's turn-around stop: the machine stops (M00) and the operator turns the part
// around; the back end runs after Cycle Start, in the same program.
const PROGRAM = `%
O1000(TEST)
(1ST OPN)
N1(OD ROUGH)
G28U0W0
G97S1500M4
T0101
G0X44.0Z2.0M8
G1X30.0F0.2
G1Z-20.0
G0X44.0
M09
G28U0W0M05
(OPERATOR - TURN THE PART AROUND)
(1. TAKE THE PARTED PART, REMOVE THE BAR)
(2. GRIP THE FINISHED FRONT END, BACK END OUT)
(3. TOUCH OFF THE BACK FACE AS Z1.0)
(4. CLOSE THE DOOR, PRESS CYCLE START)
M00(TURN PART AROUND)
(2ND OPN - PART TURNED AROUND, Z0 = FINISHED BACK FACE)
N2(OD ROUGH)
G28U0W0
G97S1500M4
T0101
G0X44.0Z2.0M8
G1X36.0F0.2
G1Z-10.0
G0X44.0
M09
G28U0W0M05
M30
%
`;

describe('M00 turn-around stop', () => {
  it('splits the program into two clampings, the part turned around in the second', () => {
    expect(listSections(PROGRAM)).toHaveLength(2);
    const job = buildJob(PROGRAM, { mode: 'full', extras: false });
    expect(job.setups.map((s) => s.name)).toEqual(['1ST OP', '2ND OP']);
    expect(job.setups[1].orient).not.toBe(job.setups[0].orient);
  });

  it('an ordinary M00 does not turn the part around', () => {
    const plain = PROGRAM.replace('M00(TURN PART AROUND)', 'M00');
    expect(listSections(plain)).toHaveLength(1);
  });
});
