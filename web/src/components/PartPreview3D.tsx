import { useEffect, useRef, useState } from 'react';
import * as THREE from 'three';
import { RoomEnvironment } from 'three/examples/jsm/environments/RoomEnvironment.js';
import type { SolidFeature } from '../api/types';
import type { ThreadSpan } from '../lib/partModel';
import { cutters } from '../lib/solidCuts';
import { cutSolid, sharpCorners } from '../lib/solidMesh';

type View = 'iso' | 'front' | 'top' | 'end';
/** holder rotation: [tilt about X, turn about Y]. Isometric = 35.26° tilt, 45° turn. */
const VIEWS: Record<View, [number, number]> = {
  iso: [Math.atan(1 / Math.SQRT2), -Math.PI / 4],
  front: [0, 0],
  top: [Math.PI / 2, 0],
  end: [0, -Math.PI / 2],
};

/** Thread teeth (V at the pitch) on the cylinders the threads are cut on, so a thread looks like
 *  one. pts: [p, r] with p ascending; external threads cut down to the root, internal ones out. */
function withTeeth(pts: [number, number][], threads: ThreadSpan[], internal: boolean): [number, number][] {
  const list = threads.filter((t) => t.internal === internal && t.pitch && t.pitch > 0);
  if (!list.length) return pts;
  const out: [number, number][] = [];
  for (let i = 0; i < pts.length; i++) {
    out.push(pts[i]);
    const a = pts[i];
    const b = pts[i + 1];
    if (!b || Math.abs(a[1] - b[1]) > 1e-6 || Math.abs(b[0] - a[0]) < 1e-6) continue;
    const lo = Math.min(a[0], b[0]);
    const hi = Math.max(a[0], b[0]);
    for (const t of list) {
      const crest = (internal ? t.minor : t.major) / 2;
      if (Math.abs(a[1] - crest) > 0.6) continue;
      const from = Math.max(lo, t.p0);
      const to = Math.min(hi, t.p1);
      const P = t.pitch as number;
      if (to - from < P) continue;
      const root = (internal ? t.major : t.minor) / 2;
      const teeth: [number, number][] = [];
      for (let q = from; q + P <= to + 1e-9; q += P) {
        teeth.push([q, a[1]], [q + P / 2, root], [q + P, a[1]]);
      }
      if (a[0] > b[0]) teeth.reverse();
      out.push(...teeth);
    }
  }
  return out;
}

/**
 * The part: revolved from its outline (outer and inner, part coordinates), threads cut as teeth,
 * with the non-turned features the drawing shows (cross holes, saddle cuts, flats, hexagons,
 * slots) cut into it. Shown in true isometric (orthographic) like the drawing's pictorial view,
 * with each diameter labelled on the part. Drag to turn; Iso / Front / Top / End to snap.
 * Renders only when something changes (no animation loop), so it costs nothing while idle.
 */
export default function PartPreview3D({
  outer,
  inner,
  solid = [],
  threads = [],
  height = 300,
}: {
  outer: [number, number][];
  inner: [number, number][];
  /** Non-turned features (cross holes, saddle cuts, flats ...) cut into the turned body. */
  solid?: SolidFeature[];
  threads?: ThreadSpan[];
  height?: number;
}) {
  const host = useRef<HTMLDivElement>(null);
  const overlay = useRef<HTMLDivElement>(null);
  const api = useRef<{ setView: (v: View) => void; setLabels: (on: boolean) => void } | null>(null);
  const [view, setView] = useState<View>('iso');
  const [labels, setLabels] = useState(true);

  useEffect(() => {
    const el = host.current;
    const ov = overlay.current;
    if (!el || !ov || outer.length < 2) return;
    let renderer: THREE.WebGLRenderer;
    try {
      renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
    } catch {
      el.textContent = 'This browser has no WebGL: the 3D view cannot be shown.';
      return;
    }
    renderer.setPixelRatio(Math.min(2, window.devicePixelRatio || 1));
    renderer.toneMapping = THREE.ACESFilmicToneMapping;
    el.prepend(renderer.domElement);
    const scene = new THREE.Scene();
    const pmrem = new THREE.PMREMGenerator(renderer);
    const env = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;
    scene.environment = env;

    // profile in (radius, axial) for LatheGeometry: outer front→back, then inner back→front
    const L = outer[outer.length - 1][0];
    const out2 = withTeeth(outer, threads, false);
    const inn0 = inner.length ? inner : [[0, 0] as [number, number], [L, 0] as [number, number]];
    const inn = withTeeth(inn0, threads, true);
    const pts: THREE.Vector2[] = [];
    pts.push(new THREE.Vector2(Math.max(inn[0][1], 0.001), 0));
    for (const [p, r] of out2) pts.push(new THREE.Vector2(r, p));
    pts.push(new THREE.Vector2(Math.max(inn[inn.length - 1][1], 0.001), L));
    for (let i = inn.length - 1; i >= 0; i--)
      pts.push(new THREE.Vector2(Math.max(inn[i][1], 0.001), inn[i][0]));
    // corners stay sharp (faces, shoulders, chamfers, thread flanks); real curves shade smooth
    const body = new THREE.LatheGeometry(sharpCorners(pts), 128);
    body.computeVertexNormals();
    const geo = cutSolid(body, cutters(solid, outer, L).cuts);
    if (geo !== body) body.dispose();
    const mat = new THREE.MeshStandardMaterial({
      color: 0x9aa3ad,
      metalness: 0.9,
      roughness: 0.28,
      side: THREE.DoubleSide,
    });
    const part = new THREE.Mesh(geo, mat);
    part.rotation.z = Math.PI / 2; // axis along X, front face (p = 0) on the right
    part.position.x = L / 2;
    // feature edges, as on a CAD view
    const edges = new THREE.LineSegments(
      new THREE.EdgesGeometry(geo, 25),
      new THREE.LineBasicMaterial({ color: 0x1f2937, transparent: true, opacity: 0.55 }),
    );
    part.add(edges);
    const holder = new THREE.Group();
    holder.add(part);
    scene.add(holder);
    const key = new THREE.DirectionalLight(0xffffff, 1.5);
    key.position.set(-1, 2, 3);
    const rim = new THREE.DirectionalLight(0xffffff, 0.6);
    rim.position.set(2, -1, -2);
    scene.add(key, rim, new THREE.AmbientLight(0xffffff, 0.3));

    const maxR = Math.max(...outer.map((o) => o[1]), 1);
    const camera = new THREE.OrthographicCamera(-1, 1, 1, -1, -5000, 5000);
    camera.position.set(0, 0, 1000);
    // show the end with a bore / recess when only one end has one (that is what the
    // drawing's pictorial shows), else the front
    const backHollow = inn0[inn0.length - 1][1] > 1e-6 && inn0[0][1] <= 1e-6;
    let [rotY, rotX] = VIEWS.iso;
    if (backHollow) rotX = -rotX;
    let showLabels = true;

    // diameter labels: one per cylinder, at its top silhouette
    const marks: { p: number; r: number; text: string }[] = [];
    for (let i = 1; i < outer.length; i++) {
      const [p0, r0] = outer[i - 1];
      const [p1, r1] = outer[i];
      if (Math.abs(r0 - r1) < 1e-6 && Math.abs(p1 - p0) > 1e-6)
        marks.push({ p: (p0 + p1) / 2, r: r0, text: `Ø${(2 * r0).toFixed(3)}` });
    }
    for (const t of threads)
      marks.push({ p: (t.p0 + t.p1) / 2, r: (t.internal ? t.minor : t.major) / 2, text: t.label });
    const tags = marks.map((m) => {
      const d = document.createElement('div');
      d.className =
        'pointer-events-none absolute whitespace-nowrap rounded border border-slate-300 bg-white/90 px-1 py-px font-mono text-[10px] font-semibold text-blue-900 shadow-sm';
      d.textContent = m.text;
      ov.appendChild(d);
      return d;
    });

    const fit = () => {
      const w = el.clientWidth || 600;
      renderer.setSize(w, height, false);
      renderer.domElement.style.width = '100%';
      renderer.domElement.style.height = `${height}px`;
      const aspect = w / height;
      const span = Math.max(L, maxR * 2) * 0.7;
      const halfH = Math.max(span / aspect, maxR * 1.6);
      camera.left = -halfH * aspect;
      camera.right = halfH * aspect;
      camera.top = halfH;
      camera.bottom = -halfH;
      camera.updateProjectionMatrix();
    };
    const v = new THREE.Vector3();
    const draw = () => {
      holder.rotation.set(rotY, rotX, 0);
      scene.updateMatrixWorld(true);
      renderer.render(scene, camera);
      const w = el.clientWidth || 600;
      tags.forEach((d, k) => {
        if (!showLabels) {
          d.style.display = 'none';
          return;
        }
        const m = marks[k];
        // the point of the surface that faces up on screen: try a few angles round the axis
        let best: { x: number; y: number } | null = null;
        for (let a = 0; a < 16; a++) {
          const phi = (a / 16) * Math.PI * 2;
          v.set(Math.sin(phi) * m.r, m.p, Math.cos(phi) * m.r);
          part.localToWorld(v);
          v.project(camera);
          const sx = ((v.x + 1) / 2) * w;
          const sy = ((1 - v.y) / 2) * height;
          if (!best || sy < best.y) best = { x: sx, y: sy };
        }
        if (!best) return;
        d.style.display = '';
        d.style.left = `${best.x}px`;
        d.style.top = `${best.y - 6}px`;
        d.style.transform = `translate(-50%, -100%) translateY(${(k % 3) * -14}px)`;
      });
    };
    fit();
    draw();
    api.current = {
      setView: (vw) => {
        [rotY, rotX] = VIEWS[vw];
        if (vw === 'iso' && backHollow) rotX = -rotX;
        draw();
      },
      setLabels: (on) => {
        showLabels = on;
        draw();
      },
    };

    let drag: { x: number; y: number } | null = null;
    const down = (e: PointerEvent) => {
      drag = { x: e.clientX, y: e.clientY };
      renderer.domElement.setPointerCapture(e.pointerId);
    };
    const move = (e: PointerEvent) => {
      if (!drag) return;
      rotX += (e.clientX - drag.x) * 0.01;
      rotY = Math.max(-1.6, Math.min(1.6, rotY + (e.clientY - drag.y) * 0.01));
      drag = { x: e.clientX, y: e.clientY };
      draw();
    };
    const up = () => (drag = null);
    const c = renderer.domElement;
    c.style.cursor = 'grab';
    c.style.touchAction = 'none';
    c.addEventListener('pointerdown', down);
    c.addEventListener('pointermove', move);
    c.addEventListener('pointerup', up);
    const ro = new ResizeObserver(() => {
      fit();
      draw();
    });
    ro.observe(el);
    return () => {
      api.current = null;
      ro.disconnect();
      c.removeEventListener('pointerdown', down);
      c.removeEventListener('pointermove', move);
      c.removeEventListener('pointerup', up);
      tags.forEach((d) => d.remove());
      edges.geometry.dispose();
      (edges.material as THREE.Material).dispose();
      geo.dispose();
      mat.dispose();
      env.dispose();
      pmrem.dispose();
      renderer.dispose();
      c.remove();
    };
  }, [outer, inner, solid, threads, height]);

  const btn = (on: boolean) =>
    `rounded px-2 py-0.5 text-[11px] font-medium ${on ? 'bg-slate-800 text-white' : 'bg-white/80 text-slate-700 ring-1 ring-slate-300 hover:bg-white'}`;
  return (
    <div className="relative" style={{ height }}>
      <div ref={host} style={{ height }} aria-label="3D view of the part (drag to turn)" role="img" />
      <div
        ref={overlay}
        className="pointer-events-none absolute inset-0 overflow-hidden"
        aria-hidden="true"
      />
      <div className="absolute top-2 right-2 flex gap-1">
        {(['iso', 'front', 'top', 'end'] as View[]).map((vw) => (
          <button
            key={vw}
            type="button"
            className={btn(view === vw)}
            onClick={() => {
              setView(vw);
              api.current?.setView(vw);
            }}
          >
            {vw === 'iso' ? 'Iso' : vw[0].toUpperCase() + vw.slice(1)}
          </button>
        ))}
        <button
          type="button"
          className={btn(labels)}
          aria-pressed={labels}
          onClick={() => {
            setLabels(!labels);
            api.current?.setLabels(!labels);
          }}
        >
          Ø labels
        </button>
      </div>
    </div>
  );
}
