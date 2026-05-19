'use client';

import { BrainCircuit, CheckCircle2, Filter, XCircle } from 'lucide-react';
import { cardClass, num, shortTime, type KronosDecision } from './types';

type Props = {
  decisions: KronosDecision[];
};

export function KronosFeed({ decisions }: Props) {
  return (
    <section className={`${cardClass} rounded-lg p-4`}>
      <div className="mb-4 flex items-center justify-between">
        <div>
          <h2 className="text-sm font-semibold text-zinc-100">Kronos decisions</h2>
          <p className="text-xs text-zinc-500">Latest forecast decisions and filters</p>
        </div>
        <BrainCircuit className="text-amber-300" size={18} />
      </div>

      <div className="space-y-2">
        {decisions.length === 0 ? (
          <div className="rounded border border-dashed border-zinc-800 py-8 text-center text-xs text-zinc-500">Waiting for Kronos decisions.</div>
        ) : (
          decisions.slice(0, 18).map((decision, index) => {
            const generated = decision.generated_trade === true && !decision.filtered;
            const filtered = decision.filtered === true;
            const direction = String(decision.direction ?? decision.side ?? '--').toUpperCase();
            return (
              <article key={String(decision.id ?? `${decision.symbol}-${decision.ts}-${index}`)} className="rounded border border-zinc-900 bg-zinc-950 px-3 py-3">
                <div className="flex items-start justify-between gap-3">
                  <div>
                    <div className="flex items-center gap-2">
                      <span className="font-semibold text-zinc-100">{decision.symbol}</span>
                      <span className={direction.includes('LONG') ? 'text-emerald-300' : direction.includes('SHORT') ? 'text-rose-300' : 'text-zinc-400'}>{direction}</span>
                    </div>
                    <div className="mt-1 text-xs text-zinc-500">
                      conf {num(decision.confidence).toFixed(0)} · RR {num(decision.rr, num(decision.rr_at_entry)).toFixed(2)} · horizon {decision.horizon ?? '--'}
                    </div>
                  </div>
                  <div className="flex items-center gap-1 text-xs">
                    {generated ? <CheckCircle2 size={14} className="text-emerald-300" /> : filtered ? <Filter size={14} className="text-amber-300" /> : <XCircle size={14} className="text-zinc-500" />}
                    <span className={generated ? 'text-emerald-300' : filtered ? 'text-amber-300' : 'text-zinc-500'}>{generated ? 'trade' : filtered ? 'filtered' : 'no trade'}</span>
                  </div>
                </div>
                <p className="mt-2 text-xs leading-relaxed text-zinc-400">{decision.filter_reason ?? decision.reason ?? 'No reason provided.'}</p>
                <div className="mt-2 text-[11px] text-zinc-600">{shortTime(decision.ts)}</div>
              </article>
            );
          })
        )}
      </div>
    </section>
  );
}

