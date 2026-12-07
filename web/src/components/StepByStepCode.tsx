/**
 * The generated program step by step: every operation (one per tool, plus the operator's
 * turn-around stop) with exactly the program lines that make it, so each feature of the table
 * can be followed into the code. Line ranges come from the generator (first_line / last_line).
 */
import { motion } from 'framer-motion';
import { Hand } from 'lucide-react';
import { useState } from 'react';
import type { GenPreview } from '../api/types';

type Op = GenPreview['operations'][number];

interface Step {
  key: string;
  title: string;
  op: Op | null;
  first: number;
  last: number;
  kind: 'start' | 'first' | 'turn' | 'second' | 'end';
}

function steps(ops: Op[], lineCount: number): Step[] | null {
  if (!ops.length || ops.some((o) => !o.first_line || !o.last_line)) return null;
  const out: Step[] = [];
  const first = ops[0].first_line as number;
  if (first > 1)
    out.push({
      key: 'start',
      title: 'Program start (number, part, material, Z0)',
      op: null,
      first: 1,
      last: first - 1,
      kind: 'start',
    });
  let turned = false;
  ops.forEach((o, k) => {
    const turn = o.key === 'turn';
    out.push({
      key: `op${k}`,
      title: o.label,
      op: o,
      first: o.first_line as number,
      last: o.last_line as number,
      kind: turn ? 'turn' : turned ? 'second' : 'first',
    });
    if (turn) turned = true;
  });
  const last = ops[ops.length - 1].last_line as number;
  if (last < lineCount)
    out.push({ key: 'end', title: 'Program end', op: null, first: last + 1, last: lineCount, kind: 'end' });
  return out;
}

const TONE: Record<Step['kind'], { box: string; dot: string }> = {
  start: { box: 'border-slate-200 bg-slate-50', dot: 'bg-slate-400' },
  first: { box: 'border-slate-200 bg-white', dot: 'bg-brand-600' },
  turn: { box: 'border-rose-300 bg-rose-50', dot: 'bg-rose-600' },
  second: { box: 'border-amber-200 bg-amber-50/60', dot: 'bg-amber-500' },
  end: { box: 'border-slate-200 bg-slate-50', dot: 'bg-slate-400' },
};

export default function StepByStepCode({ operations, text }: { operations: Op[]; text: string }) {
  const lines = text.replace(/\n$/, '').split('\n');
  const list = steps(operations, lines.length);
  const [open, setOpen] = useState<Set<string>>(new Set());
  const all = !!list && open.size === list.length;

  if (!list)
    // an older server without line ranges: the plain list
    return (
      <ol className="space-y-1.5" aria-label="Operations">
        {operations.map((o, k) => (
          <li key={k} className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm">
            <span className="font-medium">
              {k + 1}. {o.label}
            </span>{' '}
            <span className="text-xs text-slate-600">· {o.summary}</span>
          </li>
        ))}
      </ol>
    );

  const toggle = (key: string) =>
    setOpen((s) => {
      const n = new Set(s);
      if (n.has(key)) n.delete(key);
      else n.add(key);
      return n;
    });
  let num = 0;

  return (
    <div>
      <div className="mb-1.5 flex items-center justify-between gap-2">
        <p className="text-sm font-semibold text-slate-800">Step by step: the program for each feature</p>
        <button
          type="button"
          className="text-xs font-medium text-brand-700 hover:underline"
          onClick={() => setOpen(all ? new Set() : new Set(list.map((s) => s.key)))}
        >
          {all ? 'Collapse all' : 'Show all code'}
        </button>
      </div>
      <ol className="space-y-1.5" aria-label="Operations, step by step">
        {list.map((s, k) => {
          const counted = s.kind !== 'start' && s.kind !== 'end';
          if (counted) num++;
          const isOpen = open.has(s.key);
          const tone = TONE[s.kind];
          return (
            <motion.li
              key={s.key}
              initial={{ opacity: 0, x: -8 }}
              animate={{ opacity: 1, x: 0 }}
              transition={{ delay: k * 0.04, duration: 0.25 }}
              className={`rounded-lg border text-sm ${tone.box}`}
            >
              <button
                type="button"
                onClick={() => toggle(s.key)}
                aria-expanded={isOpen}
                className="flex w-full flex-wrap items-center gap-x-2 gap-y-1 px-3 py-2 text-left"
              >
                <span
                  className={`inline-flex h-5 min-w-5 items-center justify-center rounded-full px-1 text-[11px] font-bold text-white ${tone.dot}`}
                  aria-hidden="true"
                >
                  {s.kind === 'turn' ? <Hand size={12} /> : counted ? num : '·'}
                </span>
                <span className="font-medium">{s.title}</span>
                {s.op?.tool_code && <span className="badge-gray font-mono">{s.op.tool_code}</span>}
                {s.op?.rpm ? <span className="badge-blue">{s.op.rpm} rpm</span> : null}
                {s.kind === 'turn' && <span className="badge-red">Operator</span>}
                <span className="ml-auto font-mono text-[11px] text-slate-500">
                  lines {s.first}–{s.last} {isOpen ? '▾' : '▸'}
                </span>
                {s.op && <span className="basis-full pl-7 text-xs text-slate-600">{s.op.summary}</span>}
              </button>
              {isOpen && (
                <pre className="mx-3 mb-2 max-h-80 overflow-auto rounded-md bg-slate-900 px-3 py-2 font-mono text-xs leading-5 text-slate-100">
                  {lines.slice(s.first - 1, s.last).map((ln, i) => (
                    <div
                      key={i}
                      className={/^M00/.test(ln) || /^\(OPERATOR|^\(\d\. /.test(ln) ? 'text-rose-300' : ''}
                    >
                      <span className="mr-3 inline-block w-8 select-none text-right text-slate-500">
                        {s.first + i}
                      </span>
                      {ln}
                    </div>
                  ))}
                </pre>
              )}
            </motion.li>
          );
        })}
      </ol>
    </div>
  );
}
