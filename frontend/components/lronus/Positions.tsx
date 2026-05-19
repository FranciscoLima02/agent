'use client';

import { Clock, ShieldCheck, Target, TrendingDown, TrendingUp } from 'lucide-react';
import { boolish, cardClass, num, pctValue, pnlClass, price, sideOf, type Position } from './types';

type Props = {
  positions: Position[];
};

function minutesOpen(position: Position): string {
  const raw = position.opened_at ?? position.created_at;
  if (!raw) return '--';
  const started = new Date(raw).getTime();
  if (Number.isNaN(started)) return '--';
  const minutes = Math.max(0, Math.floor((Date.now() - started) / 60000));
  if (minutes < 60) return `${minutes}m`;
  return `${Math.floor(minutes / 60)}h ${minutes % 60}m`;
}

function tpProgress(position: Position): number {
  const rawBackendProgress = (position as Position & { target_progress?: number | null }).target_progress;
  if (rawBackendProgress != null && Number.isFinite(Number(rawBackendProgress))) {
    const backendProgress = Number(rawBackendProgress);
    return Math.max(0, Math.min(100, backendProgress * 100));
  }
  const side = sideOf(position);
  const entry = num(position.entry_price, num(position.avg_price));
  const mark = num(position.mark_price, num(position.current_price, entry));
  const tp = num(position.tp_price);
  if (!entry || !tp || tp === entry) return 0;
  if (side === 'long') return Math.max(0, Math.min(100, ((mark - entry) / (tp - entry)) * 100));
  return Math.max(0, Math.min(100, ((entry - mark) / (entry - tp)) * 100));
}

export function Positions({ positions }: Props) {
  return (
    <section className={`${cardClass} rounded-lg p-4`}>
      <div className="mb-4 flex items-center justify-between">
        <div>
          <h2 className="text-sm font-semibold text-zinc-100">Open positions</h2>
          <p className="text-xs text-zinc-500">Live mark price, TP/SL distance and guard status</p>
        </div>
        <span className="rounded border border-zinc-800 px-2 py-1 text-xs text-zinc-400">{positions.length} active</span>
      </div>

      {positions.length === 0 ? (
        <div className="rounded-md border border-dashed border-zinc-800 py-10 text-center text-sm text-zinc-500">No open positions.</div>
      ) : (
        <div className="grid gap-3 xl:grid-cols-2">
          {positions.map((position) => {
            const side = sideOf(position);
            const entry = num(position.entry_price, num(position.avg_price));
            const mark = num(position.mark_price, num(position.current_price, entry));
            const pnl = num(position.unrealized_pnl, num(position.unrealised_pnl, num(position.pnl)));
            const pnlPct = pctValue(position.pnl_pct, entry ? ((side === 'long' ? mark - entry : entry - mark) / entry) * 100 : 0);
            const tp = num(position.tp_price);
            const sl = num(position.sl_price);
            const tpDistance = entry && tp ? Math.abs((tp - mark) / mark) * 100 : 0;
            const slDistance = entry && sl ? Math.abs((mark - sl) / mark) * 100 : 0;
            const progress = tpProgress(position);

            return (
              <article key={String(position.position_id ?? position.id ?? position.symbol)} className="rounded-lg border border-zinc-800 bg-zinc-950 p-4">
                <div className="flex items-start justify-between gap-3">
                  <div>
                    <div className="flex items-center gap-2">
                      <h3 className="text-lg font-semibold text-zinc-100">{position.symbol}</h3>
                      <span className={`rounded px-2 py-0.5 text-xs font-semibold ${side === 'long' ? 'bg-emerald-400/10 text-emerald-300' : 'bg-rose-400/10 text-rose-300'}`}>
                        {side.toUpperCase()}
                      </span>
                      {boolish(position.sl_guard_triggered) && (
                        <span className="inline-flex items-center gap-1 rounded bg-amber-400/10 px-2 py-0.5 text-xs text-amber-200">
                          <ShieldCheck size={12} /> SL guard
                        </span>
                      )}
                    </div>
                    <div className="mt-1 flex items-center gap-2 text-xs text-zinc-500">
                      <Clock size={12} />
                      {minutesOpen(position)} open · {num(position.leverage)}x · margin {price(position.margin)}
                    </div>
                  </div>
                  <div className="text-right">
                    <div className={`font-mono text-xl font-semibold tabular-nums ${pnlClass(pnl)}`}>{pnl >= 0 ? '+' : ''}{pnl.toFixed(2)} USDT</div>
                    <div className={`text-xs ${pnlClass(pnlPct)}`}>{pnlPct >= 0 ? '+' : ''}{pnlPct.toFixed(2)}%</div>
                  </div>
                </div>

                <div className="mt-4 grid grid-cols-2 gap-3 text-xs md:grid-cols-4">
                  <div>
                    <div className="text-zinc-500">Entry</div>
                    <div className="font-mono text-zinc-100">{price(entry)}</div>
                  </div>
                  <div>
                    <div className="text-zinc-500">Mark</div>
                    <div className="font-mono text-zinc-100">{price(mark)}</div>
                  </div>
                  <div>
                    <div className="flex items-center gap-1 text-zinc-500"><Target size={12} /> TP dist.</div>
                    <div className="font-mono text-emerald-300">{tpDistance.toFixed(2)}%</div>
                  </div>
                  <div>
                    <div className="flex items-center gap-1 text-zinc-500">{side === 'long' ? <TrendingDown size={12} /> : <TrendingUp size={12} />} SL dist.</div>
                    <div className="font-mono text-rose-300">{slDistance.toFixed(2)}%</div>
                  </div>
                </div>

                <div className="mt-4">
                  <div className="mb-1 flex justify-between text-[11px] text-zinc-500">
                    <span>Entry {price(entry)}</span>
                    <span>TP progress {progress.toFixed(0)}%</span>
                    <span>TP {price(tp)}</span>
                  </div>
                  <div className="h-2 overflow-hidden rounded-full bg-zinc-900">
                    <div className="h-full rounded-full bg-amber-300 transition-all duration-500" style={{ width: `${progress}%` }} />
                  </div>
                </div>
              </article>
            );
          })}
        </div>
      )}
    </section>
  );
}
