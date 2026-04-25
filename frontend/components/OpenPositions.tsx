'use client';

import React from 'react';
import { Layers, ArrowUpRight, ArrowDownRight, AlertTriangle } from 'lucide-react';
import { fmtAmount, fmtPrice, pnlColor } from '@/lib/utils';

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
          {positions.map((p) => {
            const isLong = p.side === 'long';
            const liqWarning = p.liq_price > 0 && isLong
              ? (p.avg_price - p.liq_price) / p.avg_price < 0.05
              : p.liq_price > 0
              ? (p.liq_price - p.avg_price) / p.avg_price < 0.05
              : false;

            return (
              <div
                key={p.position_id}
                className={`rounded-lg p-3 ${isLong ? 'glow-green' : 'glow-red'}`}
                style={{
                  background: 'var(--bg-secondary)',
                  border: `1px solid ${isLong ? 'rgba(0,224,106,0.25)' : 'rgba(255,68,102,0.25)'}`,
                }}
              >
                <div className="flex items-center justify-between mb-2">
                  <div className="flex items-center gap-2">
                    {isLong
                      ? <span className="badge-green text-[10px] px-2 py-0.5 rounded-full flex items-center gap-1"><ArrowUpRight size={10}/>LONG</span>
                      : <span className="badge-red  text-[10px] px-2 py-0.5 rounded-full flex items-center gap-1"><ArrowDownRight size={10}/>SHORT</span>
                    }
                    <span className="text-xs font-mono text-[var(--text-primary)]">{p.symbol}</span>
                    <span className="badge-purple text-[10px] px-1.5 py-0.5 rounded">{p.leverage}x</span>
                  </div>
                  <span className={`text-sm font-bold font-mono ${pnlColor(p.unrealised_pnl)}`}>
                    {p.unrealised_pnl > 0 ? '+' : ''}{p.unrealised_pnl.toFixed(4)}
                  </span>
                </div>

                <div className="grid grid-cols-3 gap-2 text-[11px]">
                  <div>
                    <span className="text-[var(--text-muted)]">Entry </span>
                    <span className="font-mono text-[var(--text-primary)]">{fmtPrice(p.avg_price)}</span>
                  </div>
                  <div>
                    <span className="text-[var(--text-muted)]">Size </span>
                    <span className="font-mono text-[var(--text-primary)]">{fmtAmount(p.vol)}</span>
                  </div>
                  <div>
                    <span className="text-[var(--text-muted)]">Margin </span>
                    <span className="font-mono text-[var(--text-primary)]">{fmtAmount(p.margin, 6)}</span>
                  </div>
                  <div className={`col-span-3 flex items-center gap-1 ${liqWarning ? 'text-red-400' : 'text-[var(--text-muted)]'}`}>
                    {liqWarning && <AlertTriangle size={10} />}
                    <span>Liq </span>
                    <span className="font-mono">{fmtPrice(p.liq_price)}</span>
                    {liqWarning && <span className="text-[10px] font-bold"> ⚠ NEAR LIQUIDATION</span>}
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
