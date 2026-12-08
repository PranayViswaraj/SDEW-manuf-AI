/**
 * The drilling program on the machine in 3D: the stock block on the table, the tool coming down
 * hole by hole (spot drill, drill, reamer, tap), each hole cut as the tool goes in. Driven by the
 * generator's per-hole timing (moves), so it plays exactly the order and depths of the program.
 *
 * Frame: X right, Y away from the operator, Z up; Z0 = top face of the stock (as G54 in the
 * program). Tapped holes show a real internal helix (ISO profile), right hand.
 */
import { useEffect, useMemo, useRef, useState } from 'react';
import * as THREE from 'three';
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js';
import { RoomEnvironment } from 'three/examples/jsm/environments/RoomEnvironment.js';
import { helixThreadGeometry } from '../lib/threadMesh';

export interface DrillMove {
  tool: number;
  kind: 'spot' | 'drill' | 'ream' | 'tap';
  dia: number;
  hole: number;
  x: number;
  y: number;
  r: number;
  z: number;
  t0: number;
  t1: number;
  t2: number;
}

export interface SimHole {
  n: number;
  x: number;
  y: number;
  pitch?: number | null;
}

interface Props {
  stock: { x: number; y: number; z: number };
  origin: 'corner' | 'centre';
  holes: SimHole[];
  moves: DrillMove[];
}

const SAFE_Z = 60;
const POINT = 0.3;

/** what each hole looks like at time t */
interface HoleState {
  dia: number; // hole size so far (0 = not drilled)
  tip: number; // deepest Z reached (drill point), 0 = none
  spot: number; // spot chamfer diameter
  thread: { major: number; pitch: number; depth: number } | null;
}

function holeStates(moves: DrillMove[], holes: SimHole[], t: number): Map<number, HoleState> {
  const st = new Map<number, HoleState>();
  for (const h of holes) st.set(h.n, { dia: 0, tip: 0, spot: 0, thread: null });
  for (const m of moves) {
    if (t <= m.t0) continue;
    const s = st.get(m.hole);
    if (!s) continue;
    const f = Math.min(1, (t - m.t0) / Math.max(1e-6, m.t1 - m.t0));
    const zNow = m.r + (m.z - m.r) * f; // tool tip
    if (zNow >= 0) continue;
    if (m.kind === 'spot') s.spot = Math.max(s.spot, Math.min(m.dia, -2 * zNow));
    else if (m.kind === 'tap') {
      const h = holes.find((q) => q.n === m.hole);
      const pitch = h?.pitch ?? 1;
      const depth = -zNow;
      s.thread = { major: m.dia, pitch, depth: Math.max(s.thread?.depth ?? 0, depth) };
    } else {
      s.dia = Math.max(s.dia, m.dia);
      const pointZ = zNow; // tip of the point
      s.tip = Math.min(s.tip, pointZ);
    }
  }
  return st;
}

function toolMesh(kind: DrillMove['kind'], dia: number, mat: THREE.Material, flute: THREE.Material) {
  const g = new THREE.Group();
  const r = dia / 2;
  const len = Math.max(30, dia * 5);
  if (kind === 'spot') {
    const cone = new THREE.Mesh(new THREE.ConeGeometry(r, r, 48), mat);
    cone.rotation.x = -Math.PI / 2; // apex down (-Z)
    cone.position.z = r / 2;
    g.add(cone);
    const body = new THREE.Mesh(new THREE.CylinderGeometry(r, r, len, 48), flute);
    body.rotation.x = Math.PI / 2;
    body.position.z = r + len / 2;
    g.add(body);
  } else {
    const tipLen = kind === 'drill' ? POINT * dia : kind === 'tap' ? dia * 0.3 : 0.2;
    const tip = new THREE.Mesh(new THREE.ConeGeometry(r, tipLen, 48), mat);
    tip.rotation.x = -Math.PI / 2; // point down
    tip.position.z = tipLen / 2;
    g.add(tip);
    if (kind === 'tap') {
      const geo = helixThreadGeometry(
        {
          p0: 0,
          p1: dia * 2.5,
          major: dia,
          minor: dia * 0.82,
          pitch: Math.max(0.5, dia / 8),
          internal: false,
        },
        undefined,
        { frame: 'lathe', around: 48, perPitch: 12 },
      );
      if (geo) {
        const th = new THREE.Mesh(geo, mat);
        th.rotation.x = Math.PI / 2; // lathe frame y (axis) -> z
        th.position.z = tipLen;
        g.add(th);
      }
      const shank = new THREE.Mesh(new THREE.CylinderGeometry(r * 0.8, r * 0.8, len, 32), flute);
      shank.rotation.x = Math.PI / 2;
      shank.position.z = tipLen + len / 2;
      g.add(shank);
    } else {
      const body = new THREE.Mesh(new THREE.CylinderGeometry(r, r, len, 48), flute);
      body.rotation.x = Math.PI / 2;
      body.position.z = tipLen + len / 2;
      g.add(body);
      // two flutes (dark strips) so the spin is visible
      for (const a of [0, Math.PI]) {
        const strip = new THREE.Mesh(new THREE.BoxGeometry(r * 0.35, r * 0.35, len * 0.8), mat);
        strip.position.set(Math.cos(a) * r * 0.85, Math.sin(a) * r * 0.85, tipLen + len * 0.45);
        g.add(strip);
      }
    }
  }
  // holder
  const holder = new THREE.Mesh(
    new THREE.CylinderGeometry(Math.max(12, r + 6), Math.max(12, r + 6), 40, 48),
    flute,
  );
  holder.rotation.x = Math.PI / 2;
  holder.position.z = len + 20 + (kind === 'spot' ? r : 0);
  g.add(holder);
  return g;
}

export default function DrillSim3D({ stock, origin, holes, moves }: Props) {
  const host = useRef<HTMLDivElement | null>(null);
  const [t, setT] = useState(0);
  const [playing, setPlaying] = useState(true);
  const [speed, setSpeed] = useState(4);
  const tRef = useRef(0);
  const playRef = useRef(true);
  const speedRef = useRef(4);
  const end = useMemo(() => (moves.length ? moves[moves.length - 1].t2 + 2 : 0), [moves]);
  playRef.current = playing;
  speedRef.current = speed;

  useEffect(() => {
    tRef.current = 0;
    setT(0);
    setPlaying(true);
  }, [moves]);

  useEffect(() => {
    const el = host.current;
    if (!el) return;
    let renderer: THREE.WebGLRenderer;
    try {
      renderer = new THREE.WebGLRenderer({ antialias: true });
    } catch {
      el.textContent = 'This browser has no WebGL: the 3D view cannot be shown.';
      return;
    }
    renderer.setPixelRatio(Math.min(2, window.devicePixelRatio || 1));
    renderer.toneMapping = THREE.ACESFilmicToneMapping;
    renderer.shadowMap.enabled = true;
    el.appendChild(renderer.domElement);
    const scene = new THREE.Scene();
    scene.background = new THREE.Color('#1e293b');
    const pmrem = new THREE.PMREMGenerator(renderer);
    const env = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;
    scene.environment = env;
    const sun = new THREE.DirectionalLight('#ffffff', 1.6);
    sun.position.set(-120, -160, 260);
    sun.castShadow = true;
    sun.shadow.mapSize.set(2048, 2048);
    const span = Math.max(stock.x, stock.y) * 1.5 + 100;
    Object.assign(sun.shadow.camera, {
      left: -span,
      right: span,
      top: span,
      bottom: -span,
      near: 1,
      far: 1000,
    });
    scene.add(sun);

    const x0 = origin === 'centre' ? -stock.x / 2 : 0;
    const y0 = origin === 'centre' ? -stock.y / 2 : 0;
    const cx = x0 + stock.x / 2;
    const cy = y0 + stock.y / 2;

    // table with T-slots
    const tableMat = new THREE.MeshStandardMaterial({ color: '#4b5563', metalness: 0.6, roughness: 0.5 });
    const table = new THREE.Mesh(new THREE.BoxGeometry(stock.x * 1.5 + 80, stock.y * 1.5 + 60, 20), tableMat);
    table.position.set(cx, cy, -stock.z - 10 - 8);
    table.receiveShadow = true;
    scene.add(table);
    // parallels under the part (through holes come out clear of the table)
    const parMat = new THREE.MeshStandardMaterial({ color: '#9ca3af', metalness: 0.8, roughness: 0.3 });
    for (const yy of [y0 + 4, y0 + stock.y - 4]) {
      const par = new THREE.Mesh(new THREE.BoxGeometry(stock.x + 20, 6, 8), parMat);
      par.position.set(cx, yy, -stock.z - 4);
      par.castShadow = par.receiveShadow = true;
      scene.add(par);
    }

    const metal = new THREE.MeshStandardMaterial({
      color: '#cbd5e1',
      metalness: 0.85,
      roughness: 0.28,
      side: THREE.DoubleSide,
    });
    const holeWall = new THREE.MeshStandardMaterial({
      color: '#94a3b8',
      metalness: 0.9,
      roughness: 0.35,
      side: THREE.DoubleSide,
    });
    const spotMat = new THREE.MeshStandardMaterial({ color: '#64748b', metalness: 0.9, roughness: 0.25 });
    const toolMat = new THREE.MeshStandardMaterial({ color: '#d4a017', metalness: 0.8, roughness: 0.3 });
    const toolBody = new THREE.MeshStandardMaterial({ color: '#e5e7eb', metalness: 0.9, roughness: 0.2 });

    const partGroup = new THREE.Group();
    scene.add(partGroup);
    const disposeGroup = (g: THREE.Group) => {
      for (const c of [...g.children]) {
        g.remove(c);
        c.traverse((o) => {
          if (o instanceof THREE.Mesh) o.geometry.dispose();
        });
      }
    };

    let lastKey = '';
    const rebuild = (now: number) => {
      const st = holeStates(moves, holes, now);
      const key = [...st.entries()]
        .map(
          ([n, s]) =>
            `${n}:${s.dia.toFixed(2)}:${s.tip.toFixed(1)}:${s.spot.toFixed(1)}:${s.thread?.depth.toFixed(1) ?? ''}`,
        )
        .join('|');
      if (key === lastKey) return;
      lastKey = key;
      disposeGroup(partGroup);
      const shape = new THREE.Shape();
      shape.moveTo(x0, y0);
      shape.lineTo(x0 + stock.x, y0);
      shape.lineTo(x0 + stock.x, y0 + stock.y);
      shape.lineTo(x0, y0 + stock.y);
      shape.lineTo(x0, y0);
      for (const h of holes) {
        const s = st.get(h.n);
        if (!s) continue;
        const r = Math.max(s.dia, s.thread ? s.thread.major : 0) / 2;
        if (r > 0) {
          const path = new THREE.Path();
          path.absarc(h.x, h.y, r, 0, Math.PI * 2, true);
          shape.holes.push(path);
          // a blind (or not yet through) hole: material below the drill point
          const full = s.tip + POINT * s.dia; // where the full diameter ends
          if (s.tip > -stock.z - 1e-3) {
            const prof = [
              new THREE.Vector2(0.001, s.tip),
              new THREE.Vector2(s.dia / 2, Math.min(full, 0)),
              new THREE.Vector2(r, Math.min(full, 0)),
              new THREE.Vector2(r, -stock.z),
              new THREE.Vector2(0.001, -stock.z),
            ];
            const plug = new THREE.Mesh(new THREE.LatheGeometry(prof, 48), holeWall);
            plug.rotation.x = Math.PI / 2; // lathe y -> z
            plug.position.set(h.x, h.y, 0);
            plug.castShadow = plug.receiveShadow = true;
            partGroup.add(plug);
          }
        }
        if (s.spot > 0 && r * 2 < s.spot) {
          const ring = new THREE.Mesh(new THREE.RingGeometry(r, s.spot / 2, 48), spotMat);
          ring.position.set(h.x, h.y, 0.02);
          partGroup.add(ring);
        } else if (s.spot > 0 && r === 0) {
          const dimple = new THREE.Mesh(new THREE.CircleGeometry(s.spot / 2, 48), spotMat);
          dimple.position.set(h.x, h.y, 0.02);
          partGroup.add(dimple);
        }
        if (s.thread && s.thread.depth > 0) {
          const { major, pitch, depth } = s.thread;
          const geo = helixThreadGeometry(
            {
              p0: 0,
              p1: Math.min(depth, stock.z),
              major,
              minor: major - 1.0825 * pitch,
              pitch,
              internal: true,
            },
            undefined,
            { frame: 'lathe', around: 64, perPitch: 16 },
          );
          if (geo) {
            const th = new THREE.Mesh(geo, holeWall);
            th.rotation.x = -Math.PI / 2; // lathe y (depth) -> -z, into the part
            th.position.set(h.x, h.y, 0);
            partGroup.add(th);
          }
        }
      }
      const block = new THREE.Mesh(
        new THREE.ExtrudeGeometry(shape, { depth: stock.z, bevelEnabled: false, curveSegments: 40 }),
        metal,
      );
      block.position.z = -stock.z;
      block.castShadow = block.receiveShadow = true;
      partGroup.add(block);
    };

    // tools: one model per tool number
    const tools = new Map<number, THREE.Group>();
    for (const m of moves)
      if (!tools.has(m.tool)) {
        const g = toolMesh(m.kind, m.dia, toolMat, toolBody);
        g.visible = false;
        g.traverse((o) => {
          if (o instanceof THREE.Mesh) o.castShadow = true;
        });
        tools.set(m.tool, g);
        scene.add(g);
      }

    const camera = new THREE.PerspectiveCamera(35, 1, 1, 5000);
    camera.up.set(0, 0, 1);
    const d = Math.max(stock.x, stock.y) * 0.9 + 40;
    camera.position.set(cx - d * 0.45, cy - d * 0.95, d * 0.95);
    const controls = new OrbitControls(camera, renderer.domElement);
    controls.target.set(cx, cy, -stock.z / 2);
    controls.enableDamping = true;
    controls.update();

    const resize = () => {
      const w = el.clientWidth;
      const h = el.clientHeight;
      renderer.setSize(w, h, false);
      renderer.domElement.style.width = '100%';
      renderer.domElement.style.height = '100%';
      camera.aspect = w / Math.max(1, h);
      camera.updateProjectionMatrix();
    };
    resize();
    const ro = new ResizeObserver(resize);
    ro.observe(el);

    let spin = 0;
    let last = performance.now();
    let shown = -1;
    let frame = 0;
    const loop = (nowMs: number) => {
      frame = requestAnimationFrame(loop);
      const dt = Math.min(0.1, (nowMs - last) / 1000);
      last = nowMs;
      if (playRef.current && end > 0) {
        tRef.current = Math.min(end, tRef.current + dt * speedRef.current);
        if (tRef.current >= end) setPlaying(false);
      }
      const now = tRef.current;
      if (Math.abs(now - shown) > 0.05) {
        shown = now;
        setT(now);
      }
      rebuild(now);
      // where is the tool: in a hole, travelling between holes at R, or changing tools
      let pos: [number, number, number] = [cx, cy, SAFE_Z];
      let active: DrillMove | null = null;
      for (let i = 0; i < moves.length; i++) {
        const m = moves[i];
        const next = moves[i + 1];
        if (now < m.t0) {
          // before the first move of this tool: coming down from the change position
          const prev = moves[i - 1];
          if (!prev || prev.tool !== m.tool) {
            const k = Math.max(0, Math.min(1, (now - (m.t0 - 2)) / 2));
            pos = [m.x, m.y, SAFE_Z + (m.r - SAFE_Z) * k];
          } else {
            const k = Math.max(0, Math.min(1, (now - prev.t2) / Math.max(1e-6, m.t0 - prev.t2)));
            pos = [prev.x + (m.x - prev.x) * k, prev.y + (m.y - prev.y) * k, m.r];
          }
          active = m;
          break;
        }
        if (now <= m.t2) {
          const z =
            now <= m.t1
              ? m.r + (m.z - m.r) * ((now - m.t0) / Math.max(1e-6, m.t1 - m.t0))
              : m.z + (m.r - m.z) * ((now - m.t1) / Math.max(1e-6, m.t2 - m.t1));
          pos = [m.x, m.y, z];
          active = m;
          break;
        }
        if (!next || (next.tool !== m.tool && now - m.t2 < 1.5)) {
          // done with this tool: up and away to the tool change
          const k = Math.max(0, Math.min(1, (now - m.t2) / 1.5));
          pos = [m.x, m.y, m.r + (SAFE_Z + 80 - m.r) * k];
          active = m;
          break;
        }
      }
      for (const [n, g] of tools) g.visible = !!active && active.tool === n;
      if (active) {
        const g = tools.get(active.tool)!;
        g.position.set(pos[0], pos[1], pos[2]);
        const reversing = active.kind === 'tap' && now > active.t1 && now <= active.t2;
        if (playRef.current) spin += dt * speedRef.current * (reversing ? -1 : 1) * 25;
        g.rotation.z = spin;
      }
      controls.update();
      renderer.render(scene, camera);
    };
    frame = requestAnimationFrame(loop);

    return () => {
      cancelAnimationFrame(frame);
      ro.disconnect();
      controls.dispose();
      disposeGroup(partGroup);
      for (const g of tools.values())
        g.traverse((o) => {
          if (o instanceof THREE.Mesh) o.geometry.dispose();
        });
      table.geometry.dispose();
      for (const m of [tableMat, parMat, metal, holeWall, spotMat, toolMat, toolBody]) m.dispose();
      env.dispose();
      pmrem.dispose();
      renderer.dispose();
      renderer.domElement.remove();
    };
  }, [stock.x, stock.y, stock.z, origin, holes, moves, end]);

  const current = moves.find((m) => t >= m.t0 - 2 && t <= m.t2 + 0.3);
  const mmss = (s: number) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`;
  return (
    <div className="space-y-2">
      <div
        ref={host}
        className="relative w-full overflow-hidden rounded-lg border border-gray-300 bg-slate-800"
        style={{ height: 420 }}
      />
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <button
          className="btn-primary"
          onClick={() => {
            if (tRef.current >= end) tRef.current = 0;
            setPlaying(!playing);
          }}
        >
          {playing ? 'Pause' : 'Play'}
        </button>
        <button
          className="btn"
          onClick={() => {
            tRef.current = 0;
            setT(0);
            setPlaying(true);
          }}
        >
          Restart
        </button>
        <label className="flex items-center gap-1">
          Speed
          <select className="input w-20" value={speed} onChange={(e) => setSpeed(Number(e.target.value))}>
            {[1, 2, 4, 8, 16].map((s) => (
              <option key={s} value={s}>
                {s}×
              </option>
            ))}
          </select>
        </label>
        <input
          aria-label="Time"
          type="range"
          className="min-w-40 flex-1"
          min={0}
          max={end || 1}
          step={0.1}
          value={t}
          onChange={(e) => {
            tRef.current = Number(e.target.value);
            setT(tRef.current);
          }}
        />
        <span className="font-mono">
          {mmss(t)} / {mmss(end)}
        </span>
      </div>
      <p className="text-sm text-gray-600">
        {current
          ? `T${String(current.tool).padStart(2, '0')} ${current.kind === 'tap' ? 'tap' : current.kind === 'spot' ? 'spot drill' : current.kind} D${current.dia} — hole ${current.hole}`
          : t >= end && end > 0
            ? 'Program finished.'
            : 'Tool change.'}{' '}
        Drag to turn the view, wheel to zoom.
      </p>
    </div>
  );
}
