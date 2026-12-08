# FANUC 0i-MF (machining centre) — programming reference for ManufAI

What the milling generator, simulator and program checks must follow. Taken from the FANUC
Series 0i-MODEL F **Operator's Manual for Machining Center System, B-64604EN-2/01** (page numbers
are the manual's printed pages). Items marked **[common]** are in the companion volume
B-64604EN (common to lathe and machining centre), which was not read: they are standard FANUC
behaviour, to be confirmed on the machine. Items marked **[machine]** depend on the machine
builder or on parameters: they must be read off the shop's machine before a program is trusted.

## 1. Program format

- Block end `;` (LF / CR). Program number `O` + 4 digits; sequence numbers `N`. Comments in `( )`
  **[common]**.
- Decimal point: write every axis value with a decimal point (`X10.0`, not `X10`). Without it,
  `X10` means 10 least-input increments (0.010 mm on IS-B) unless calculator-type decimal input
  (parameter 3401 bit 0 DPI) is set **[common] [machine]**. The manual shows the difference for J:
  `J200.` is 200 min⁻¹ with calculator input, 200000 without (p.87).
- Several G codes in one block are allowed when they are in different groups; with two of the same
  group, the last one wins (p.12). An unknown G code or one without its option: alarm PS0010.
- G codes are modal (until another of the same group) or one-shot (group 00) (p.12).

## 2. Power-on / reset state (p.12)

Set by parameter 3402: G00 or G01 (bit 0), G17/G18/G19 (bits 1, 2), G90 or G91 (bit 3), clear state
at reset (bit 6 CLR). G20/G21 are not changed by reset. **Never rely on these:** every program
starts with a safe line (section 10).

## 3. G codes used by the generator (Table 2(a), pp.13-15)

| Code | Group | Meaning |
|---|---|---|
| G00 / G01 / G02 / G03 | 01 | rapid / linear / circular-helical CW / CCW |
| G04 | 00 | dwell (`G04 P` in ms, `G04 X` in s **[common]**) |
| G05.1 | 00 | AI contour control / nano smoothing (option) — Q1 on, Q0 off |
| G09 / G61 / G64 | 00 / 15 | exact stop one block / exact-stop mode / cutting mode |
| G10 / G11 | 00 | programmable data input (offsets, work offsets) / cancel |
| G15 / G16 | 17 | polar coordinates off / on |
| G17 / G18 / G19 | 02 | XY / ZX / YZ plane |
| G20 / G21 | 06 | inch / mm |
| G28 / G30 | 00 | return to 1st / 2nd-4th reference via an intermediate point |
| G40 / G41 / G42 | 07 | cutter compensation cancel / left / right (D) |
| G43 / G44 / G49 | 08 | tool length compensation + / − / cancel (H) |
| G50 / G51 | 11 | scaling cancel / scaling (option, parameter 8132 bit 5) |
| G50.1 / G51.1 | 22 | programmable mirror image cancel / on |
| G52 / G53 | 00 | local coordinate system / machine coordinates (one-shot) |
| G54-G59, G54.1 P | 14 | work offsets 1-6 / additional work offsets |
| G65 / G66 / G67 | 00 / 12 | macro call / modal call / cancel |
| G68 / G69 | 16 | coordinate rotation / cancel |
| G73-G89 | 09 | drilling canned cycles; G80 cancel |
| G90 / G91 | 03 | absolute / incremental |
| G94 / G95 | 05 | feed per minute / per revolution |
| G98 / G99 | 10 | canned cycle return to initial level / R level |

## 4. Drilling canned cycles (section 5.1, pp.38-74)

Six operations (p.38): 1 position X/Y (rapid), 2 rapid to R, 3 machine the hole, 4 action at the
bottom, 5 back to R, 6 rapid to the initial level. Drilling axis from the plane: G17 → Z (p.39).

| Cycle | Format | Down | Bottom | Up | Use |
|---|---|---|---|---|---|
| G73 | `X Y Z R Q F K` | pecks of Q, back off d (param 5114) | — | rapid | high-speed peck (chip break) |
| G74 | `X Y Z R P F K` | feed, spindle CCW | dwell P, spindle CW | feed | left-hand tap |
| G76 | `X Y Z R Q P F K` | feed | dwell, oriented stop, shift Q (dir. param 5148) | rapid | fine boring |
| G81 | `X Y Z R F K` | feed | — | rapid | drill, spot drill |
| G82 | `X Y Z R P F K` | feed | dwell P | rapid | counterbore / spot face to depth |
| G83 | `X Y Z R Q F K` | pecks of Q, full retract to R, re-enter to d above (param 5115) | — | rapid | deep hole peck |
| G84 | `X Y Z R P F K` | feed, spindle CW | dwell, spindle CCW | feed | right-hand tap |
| G85 | `X Y Z R F K` | feed | — | feed | ream / bore |
| G86 | `X Y Z R F K` | feed | spindle stop | rapid | bore |
| G87 | `X Y Z R Q P F K` | (back boring from below) | | | back boring |
| G88 | `X Y Z R P F K` | feed | dwell, spindle stop, manual | | bore, manual out |
| G89 | `X Y Z R P F K` | feed | dwell P | feed | bore with dwell |

Rules (pp.40-74):
- Z = hole bottom, R = R level: absolute in G90, from R / from the initial level in G91 (p.40).
- Cycles are modal; drilling data stays until changed or cancelled. Give all data in the first
  block, then only what changes (p.40). A block with no X, Y, Z, R does no drilling.
- G98 returns to the initial level, G99 to R; usually G99 between holes, G98 on the last (p.40).
- K = repeats in that block only, 0-9999; K0 stores the data without drilling. Equally spaced
  repeats need G91 for the first hole, or every repeat drills the same spot (p.41).
- Cancel with G80 or any group-01 code (G00-G03). G80 clears R, Z and the other drilling data
  (pp.41, 70). Never put G00-G03 in the same block as a cycle: it cancels the cycle.
- Q and P are stored only in blocks that drill (p.42). **Q is shared**: the G76/G87 shift and the
  G73/G83 peck depth are the same modal Q (p.47) — set it explicitly in every cycle.
- G76/G87: Q positive (sign ignored), direction from parameter 5148 **[machine]** (p.47).
- Spindle: start it with M03 before G73/G76/G81-G83/G85-G89 (p.42); an M code in a cycle block
  runs at the first positioning only.
- Single block stops at the end of operations 1, 2 and 6 (p.41).
- Tool offsets are ignored in a drilling cycle; G43/G44 given in a cycle block apply after
  positioning to R (p.42).
- Dwell P: examples use `P1000` = 1 s, so P is in ms (pp.47-70).

## 5. Rigid tapping (section 5.2, pp.75-88)

- Rigid mode: `M29 S_` before G84/G74, or in the G84 block, or G84 alone when parameter 5200
  bit 0 = 1 (p.76) **[machine]** — the M code is parameter 5210 (0 → M29).
- Lead: in G94, F (mm/min) = lead × S; in G95, F (mm/rev) = lead (p.76). The generator uses
  `G94` with F = pitch × S, both written out.
- Nothing between M29 and G84: an S word or axis move there is alarm PS0203; M29 inside the
  cycle is PS0204 (p.77). Changing the drilling axis in rigid mode: PS0206. S above the gear
  maximum, or under G96: PS0200. G80 clears S to S0: give S again after the cycle.
- Peck rigid tapping: Q = depth per peck, retract/start distance in parameter 5213 (p.83).
- Overrides are fixed at 100% during the tap except extraction override (parameter 5211) (p.86).

## 6. Tool length compensation (section 6.1, pp.181-193)

- `G43 Z_ H_` adds offset H to the programmed Z (G44 subtracts). H replaces, never adds:
  `G43 Z100. H1` with H1 = 20 goes to 120; switching to H2 = 30 goes to 130 (p.182).
- G49 or H0 cancels. Give G43 with a Z move, after the tool change and before the tool
  goes near the part (alarm PS0027 if no axis is given in a type-C block).
- G53, G28 and G30 cancel the compensation vector for the axis they move (6.1.2).
- Start tool length compensation **before** G41/G42: starting or cancelling it inside cutter
  compensation stops look-ahead (pp.189-190).

## 7. Cutter radius compensation (sections 6.5-6.7, pp.202-266)

- Start-up: `G00/G01 G41/G42 X_ Y_ D_` in the plane (G17). A G02/G03 start-up or cancel block is
  alarm PS0034 "ONLY G00/G01 ALLOWED IN STUP/EXT BLK" (p.203). The start-up move must be longer
  than the tool radius, and it must approach the first contour element from the side the tool
  will cut on.
- Cancel with `G40` (or D0) on a G00/G01 move off the contour (p.203). Never cancel on a block
  without motion (the tool jumps perpendicular to the last block).
- Changing the plane in offset mode: PS0037 (p.203).
- Look-ahead: the CNC reads N blocks (parameter 19625). The interference check needs 3 moving
  blocks; with M blocks without motion among N, it works only while M ≤ N − 3 (p.254). The
  generator therefore never puts more than one non-moving block (M-code, dwell, comment line) in
  a compensated contour.
- Interference (overcut) gives PS0041 "INTERFERENCE IN CUTTER COMPENSATION" (parameter 5008 bits
  1 CNC, 3 CNV) — e.g. an inside arc smaller than the tool radius, or a step narrower than the
  tool. The generator must check this itself before writing G41/G42: inside corner radius ≥ tool
  radius, slot width ≥ tool diameter.
- Negative D swaps G41/G42 (p.204). D is 1-3 digits; D0 is always 0.
- No intersection between two compensated paths: PS0033 (p.218).
- Climb milling with a right-hand spindle (M03) on an outside contour is G41.

## 8. Other functions

- `,C_` / `,R_` at the end of a G01/G02/G03 block inserts a chamfer / corner radius (p.89);
  not in a threading block (PS0050).
- `G68 X_ Y_ R_` rotates the coordinates (R positive = CCW) until `G69` (p.278). Scaling
  `G51 X_ Y_ P_` / `G50` in separate blocks (p.272). Programmable mirror `G51.1` / `G50.1`.
- `G10 L10/L11/L12/L13 P_ R_`: geometry / wear values for H / D (tool memory C) (p.269).
  `G10 L2 P_ X_ Y_ Z_` work offset **[common]**.
- `G72.1` / `G72.2` figure copy (rotary / linear) call a subprogram (p.174). Subprograms
  `M98 P_` / `M99`; in a canned cycle M98 must be alone in its block (p.56).
- G05.1 Q1 AI contour control (option) for high-feed contour and 3D work; check the option on the
  machine **[machine]**.

## 9. Grinding cycles in the same control (section 5.6, pp.96-109)

The 0i-F has canned grinding cycles for grinding machines: G75 plunge, G77 direct
constant-dimension plunge, G78 continuous-feed surface, G79 intermittent-feed surface. Format
`G7x I_ J_ K_ <axis>_ R_ F_ P_ L_`: I first and J second depth of cut, K total depth, the axis
word the grinding range, R feed for I/J, F feed for the traverse, P dwell, L wheel-wear
compensation number. Needed later for the grinding module.

## 10. Program skeleton the generator writes (standard FANUC practice)

```
%
O1001(PART NUMBER - DESCRIPTION)
(MATERIAL ... STOCK ... Z0 = TOP FACE, X0 Y0 = ...)
G21 G17 G40 G49 G80 G90 G94          (safe line: mm, XY plane, no comp, no cycle, absolute)
G91 G28 Z0.                          (Z home first, incremental, so it never dives into the part)
G90
T1 M06                               (tool change: M06 is a builder macro [machine])
(T1 D63 FACE MILL)
G54 G00 X_ Y_ S_ M03                 (work offset, over the part, spindle on)
G43 Z50. H01 M08                     (length offset on a Z move, well clear, coolant)
...cutting...
G00 Z50. M09
M05
G91 G28 Z0.
...next tool...
G91 G28 Z0.
G28 Y0.                              (bring the table forward to unload [machine])
M30
%
```

`G91 G28 Z0.` (not `G28 Z0.` in G90, which first moves to work Z0, into the part).

## 11. To read off the shop's machine before programs are trusted [machine]

Machine make / model and travels X Y Z; spindle maximum speed and power; tool changer (M06
macro, capacity, tool numbering, whether T is pre-selected); rigid tapping set-up (parameter 5200
bit 0, M29 or not); G76 shift direction (5148); peck clearances (5114, 5115); options
(G05.1 AICC, G51 scaling, G68 rotation, G54.1 P range); decimal-point setting (3401 bit 0);
coolant / through-spindle coolant M codes; work-holding (vice, fixture) and the usual work-offset
convention (X0 Y0 at a corner or the centre, Z0 on top). And proven programs with their drawings,
as for the lathe (samples/programs), to check the generator against.
