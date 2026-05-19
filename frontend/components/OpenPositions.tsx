'use client';

import React from 'react';
import { Layers, ArrowUpRight, ArrowDownRight, AlertTriangle, Target, ShieldAlert, Timer } from 'lucide-react';
import { fmtAmount, fmtPct, fmtPrice, fmtTime, pnlColor } from '@/lib/utils';

export interface Position {
  position_id: string;
  symbol: string;
  side: 'long' | 'short';
  vol: number;
  avg_price: number;
  unrealised_pnl: number;
  leverage: number;
  liq_price: number;
  margin: number;
  current_price?: number;
  entry_price?: number;
  tp_price?: number;
  sl_price?: number;
  tp_distance_pct?: number;
  sl_distance_pct?: number;
  target_progress?: number;
  risk_reward?: number;
  opened_at?: number;
  confidence?: number;
  reason?: string;
}

interface Props {
  positions: Position[];
}

export default function OpenPositions({ positions }: Props) {
  return (
    <div className="card">
      <div className="flex items-center gap-2 mb-3">
        <Layers size={16} className="text-[var(--purple)]" />
        <h2 className="text-sm font-semibold text-[var(--text-primary)] uppercase tracking-wider">
          Open Positions
        </h2>
        <span className="ml-auto text-[10px] badge-purple px-2 py-0.5 rounded-full">
          {positions.length} open
        </span>
      </div>

      {positions.length === 0 ? (
        <div className="flex items-center justify-center h-16 rounded-lg text-xs text-[var(--text-muted)]"
             style={{ background: 'var(--bg-secondary)', border: '1px dashed var(--border)' }}>
          No open positions
        </div>
      ) : (
        <div className="space-y-2">
          {positions.map((p, index) => {
            const isLong = p.side === 'long';
            const entry = p.entry_price ?? p.avg_price;
            const current = p.current_price ?? p.avg_price;
            const tp = p.tp_price ?? 0;
            const sl = p.sl_price ?? 0;
            const tpDistance = p.tp_distance_pct ?? 0;
            const slDistance = p.sl_distance_pct ?? 0;
            const progress = Math.max(0, Math.min(1, p.target_progress ?? 0));
            const liqWarning = p.liq_price > 0 && isLong
              ? (p.avg_price - p.liq_price) / p.avg_price < 0.05
              : p.liq_price > 0
              ? (p.liq_price - p.avg_price) / p.avg_price < 0.05
              : false;

            return (
              <div
                key={`${p.position_id || p.symbol}-${p.symbol}-${p.side}-${index}`}
                className={`rounded-lg p-3 ${isLong ? 'glow-green' : 'glow-red'}`}
                style={{
                  background: 'var(--bg-secondary)',
                  border: `1px solid ${isLong ? 'rgba(0,224,106,0.25)' : 'rgba(255,68,102,0.25)'}`,
                }}
              >
                <div className="flex items-center justify-between mb-2">
                  <div className="flex min-w-0 items-center gap-2">
                    {isLong
                      ? <span className="badge-green text-[10px] px-2 py-0.5 rounded-full flex items-center gap-1"><ArrowUpRight size={10}/>LONG</span>
                      : <span className="badge-red  text-[10px] px-2 py-0.5 rounded-full flex items-center gap-1"><ArrowDownRight size={10}/>SHORT</span>
                    }
                    <span className="truncate text-xs font-mono text-[var(--text-primary)]">{p.symbol}</span>
                    <span className="badge-purple text-[10px] px-1.5 py-0.5 rounded shrink-0">{p.leverage}x</span>
                  </div>
                  <span className={`text-sm font-bold font-mono shrink-0 ${pnlColor(p.unrealised_pnl)}`}>
                    {p.unrealised_pnl > 0 ? '+' : ''}{p.unrealised_pnl.toFixed(4)}
                  </span>
                </div>

                <div className="mb-3 h-1.5 overflow-hidden rounded-full bg-[rgba(255,255,255,0.06)]">
                  <div
                    className={isLong ? 'bg-[var(--green)]' : 'bg-[var(--red)]'}
                    style={{ width: `${Math.max(3, progress * 100)}%`, height: '100%' }}
                  />
                </div>

                <div className="grid grid-cols-2 gap-2 text-[11px] sm:grid-cols-4">
                  <Metric label="Entry" value={fmtPrice(entry)} />
                  <Metric label="Mark" value={fmtPrice(current)} />
                  <Metric label="Size" value={fmtAmount(p.vol)} />
                  <Metric label="Margin" value={fmtAmount(p.margin, 4)} />
                </div>

                <div className="mt-3 grid grid-cols-2 gap-2 text-[11px]">
                  <TargetBox
                    icon={<Target size={12} />}
                    label="Take Profit"
                    value={tp > 0 ? fmtPrice(tp) : '—'}
                    sub={tp > 0 ? `${fmtPct(tpDistance)} away` : 'No TP linked'}
                    tone="green"
                  />
                  <TargetBox
                    icon={<ShieldAlert size={12} />}
                    label="Stop Loss"
                    value={sl > 0 ? fmtPrice(sl) : '—'}
                    sub={sl > 0 ? `${fmtPct(slDistance)} away` : 'No SL linked'}
                    tone="red"
                  />
                </div>

                <div className="mt-3 flex flex-wrap items-center gap-x-3 gap-y-1 text-[10px] text-[var(--text-muted)]">
                  <span>R:R <b className="text-[var(--text-primary)]">{(p.risk_reward ?? 0).toFixed(2)}</b></span>
                  {p.confidence != null && (
                    <span>Conf <b className="text-[var(--text-primary)]">{Math.round(p.confidence * 100)}%</b></span>
                  )}
                  {p.opened_at != null && (
                    <span className="inline-flex items-center gap-1"><Timer size={10} /> {fmtTime(p.opened_at)}</span>
                  )}
                  <span className={`inline-flex items-center gap-1 ${liqWarning ? 'text-red-400' : 'text-[var(--text-muted)]'}`}>
                    {liqWarning && <AlertTriangle size={10} />}
                    <span>Liq </span>
                    <span className="font-mono">{fmtPrice(p.liq_price)}</span>
                    {liqWarning && <span className="font-bold">NEAR</span>}
                  </span>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

function Metric({ label, value }: { label: string; value: string }) {
  return (
    <div className="min-w-0 rounded-md border border-[rgba(255,255,255,0.06)] bg-[rgba(10,14,26,0.45)] px-2 py-1.5">
      <div className="text-[9px] uppercase tracking-wider text-[var(--text-muted)]">{label}</div>
      <div className="truncate font-mono text-[11px] text-[var(--text-primary)]">{value}</div>
    </div>
  );
}

function TargetBox({
  icon,
  label,
  value,
  sub,
  tone,
}: {
  icon: React.ReactNode;
  label: string;
  value: string;
  sub: string;
  tone: 'green' | 'red';
}) {
  const toneClass = tone === 'green' ? 'text-[var(--green)]' : 'text-[var(--red)]';
  return (
    <div className="rounded-md border border-[rgba(255,255,255,0.07)] bg-[rgba(10,14,26,0.55)] p-2">
      <div className={`mb-1 flex items-center gap-1 text-[9px] uppercase tracking-wider ${toneClass}`}>
        {icon}
        {label}
      </div>
      <div className="font-mono text-[12px] text-[var(--text-primary)]">{value}</div>
      <div className="mt-0.5 text-[10px] text-[var(--text-muted)]">{sub}</div>
    </div>
  );
}
