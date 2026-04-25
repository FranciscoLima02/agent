'use client';

import React from 'react';
import { Zap, ArrowUpRight, ArrowDownRight, Minus } from 'lucide-react';
import { fmtAmount, fmtDateTime, fmtPrice, pnlColor, confidenceColor } from '@/lib/utils';

export interface Trade {
  trade_id?: number;
  order_id?: string;
  action: string;
  side?: string;
  symbol: string;
  price?: number;
  entry_price?: number;
  size: number;
  tp_price: number;
  sl_price: number;
  leverage: number;
  confidence?: number;
  reason?: string;
  pnl?: number;
  timestamp: number;
  success?: boolean;
  ml_prob?: number;
}

interface Props {
  trades: Trade[];
}

function ActionBadge({ action }: { action: string }) {
  const normalizedAction = action?.toLowerCase();

  if (normalizedAction === 'long') {
    return (
      <span className="badge-green text-[10px] px-2 py-0.5 rounded-full flex items-center gap-1">
        <ArrowUpRight size={10} />
        LONG
      </span>
    );
  }

  if (normalizedAction === 'short') {
    return (
      <span className="badge-red text-[10px] px-2 py-0.5 rounded-full flex items-center gap-1">
        <ArrowDownRight size={10} />
        SHORT
      </span>
    );
  }

  if (normalizedAction === 'close') {
    return (
      <span className="badge-yellow text-[10px] px-2 py-0.5 rounded-full flex items-center gap-1">
        <Minus size={10} />
        CLOSE
      </span>
    );
  }

  return (
    <span className="badge-blue text-[10px] px-2 py-0.5 rounded-full">
      {(action || 'unknown').toUpperCase()}
    </span>
  );
}

function buildTradeKey(t: Trade, index: number): string {
  /*
   * React keys must be unique inside the rendered list.
   *
   * order_id alone is not safe because paper trading can reuse IDs such as:
   * PAPER-1001, PAPER-1001, PAPER-1001...
   *
   * This composite key keeps the UI stable even when the backend sends repeated
   * paper order IDs.
   */
  return [
    t.order_id,
    t.trade_id,
    t.symbol,
    t.action,
    t.side,
    t.timestamp,
    index,
  ]
    .filter((value) => value !== undefined && value !== null && value !== '')
    .join('-');
}

export default function LiveTradeFeed({ trades }: Props) {
  return (
    <div className="card flex flex-col h-full">
      <div className="flex items-center gap-2 mb-3">
        <Zap size={16} className="text-[var(--yellow)]" />

        <h2 className="text-sm font-semibold text-[var(--text-primary)] uppercase tracking-wider">
          Live Trade Feed
        </h2>

        <span className="ml-auto text-[10px] badge-blue px-2 py-0.5 rounded-full">
          {trades.length} trades
        </span>
      </div>

      <div className="flex-1 overflow-y-auto space-y-2 pr-1" style={{ maxHeight: 320 }}>
        {trades.length === 0 ? (
          <div
            className="flex items-center justify-center h-24 rounded-lg text-xs text-[var(--text-muted)]"
            style={{
              background: 'var(--bg-secondary)',
              border: '1px dashed var(--border)',
            }}
          >
            Waiting for trades...
          </div>
        ) : (
          trades.map((t, i) => {
            const entryPrice = t.price ?? t.entry_price;
            const tradeKey = buildTradeKey(t, i);

            return (
              <div
                key={tradeKey}
                className="rounded-lg p-3 animate-slide-in"
                style={{
                  background: 'var(--bg-secondary)',
                  border: '1px solid var(--border)',
                }}
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="flex items-center gap-2 flex-wrap">
                    <ActionBadge action={t.action} />

                    <span className="text-xs text-[var(--text-primary)] font-mono">
                      {t.symbol}
                    </span>

                    {t.leverage > 1 && (
                      <span className="badge-purple text-[10px] px-1.5 py-0.5 rounded">
                        {t.leverage}x
                      </span>
                    )}
                  </div>

                  <span className="text-[10px] text-[var(--text-muted)] whitespace-nowrap">
                    {fmtDateTime(t.timestamp)}
                  </span>
                </div>

                <div className="mt-2 grid grid-cols-3 gap-x-4 gap-y-1 text-[11px]">
                  <div>
                    <span className="text-[var(--text-muted)]">Entry </span>
                    <span className="text-[var(--text-primary)] font-mono">
                      {fmtPrice(entryPrice)}
                    </span>
                  </div>

                  <div>
                    <span className="text-[var(--text-muted)]">TP </span>
                    <span className="text-emerald-400 font-mono">
                      {fmtPrice(t.tp_price)}
                    </span>
                  </div>

                  <div>
                    <span className="text-[var(--text-muted)]">SL </span>
                    <span className="text-red-400 font-mono">
                      {fmtPrice(t.sl_price)}
                    </span>
                  </div>

                  <div>
                    <span className="text-[var(--text-muted)]">Size </span>
                    <span className="text-[var(--text-primary)] font-mono">
                      {fmtAmount(t.size)}
                    </span>
                  </div>

                  {t.confidence != null && (
                    <div>
                      <span className="text-[var(--text-muted)]">Conf </span>
                      <span className={`font-mono ${confidenceColor(t.confidence)}`}>
                        {(t.confidence * 100).toFixed(0)}%
                      </span>
                    </div>
                  )}

                  {t.ml_prob != null && (
                    <div>
                      <span className="text-[var(--text-muted)]">ML </span>
                      <span className={`font-mono ${confidenceColor(t.ml_prob)}`}>
                        {(t.ml_prob * 100).toFixed(0)}%
                      </span>
                    </div>
                  )}

                  {t.pnl != null && (
                    <div className="col-span-3">
                      <span className="text-[var(--text-muted)]">PnL </span>
                      <span className={`font-mono font-bold ${pnlColor(t.pnl)}`}>
                        {t.pnl > 0 ? '+' : ''}
                        {t.pnl.toFixed(4)} USDT
                      </span>
                    </div>
                  )}
                </div>

                {t.reason && (
                  <p className="mt-1.5 text-[10px] text-[var(--text-muted)] italic truncate">
                    &ldquo;{t.reason}&rdquo;
                  </p>
                )}
              </div>
            );
          })
        )}
      </div>
    </div>
  );
}