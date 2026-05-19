'use client';

import React, { useMemo, useState } from 'react';
import { Zap, ArrowUpRight, ArrowDownRight, Minus, CheckCircle2, Clock3, XCircle } from 'lucide-react';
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
  outcome?: string;
  exit_price?: number;
  exit_reason?: string;
  exit_label?: string;
  fees?: number;
  funding?: number;
  close_source?: string;
  timestamp: number;
  success?: boolean;
  ml_prob?: number;
}

function ExitReasonBadge({ reason, label }: { reason?: string | null; label?: string | null }) {
  if (!reason && !label) return null;

  const normalized = (reason ?? '').toLowerCase();
  const tone =
    normalized === 'take_profit'
      ? 'badge-green'
      : normalized === 'stop_loss' || normalized === 'max_loss_stop'
        ? 'badge-red'
        : normalized === 'break_even_protect' || normalized === 'trailing_profit_protect'
          ? 'badge-yellow'
          : 'badge-blue';

  return (
    <span className={`${tone} text-[10px] px-1.5 py-0.5 rounded font-mono`}>
      {label ?? reason}
    </span>
  );
}

interface Props {
  trades: Trade[];
  metrics?: {
    trade_count?: number;
    open_trade_count?: number;
    wins?: number;
    losses?: number;
    win_rate?: number;
    raw_trade_count?: number;
    raw_open_trade_count?: number;
    raw_valid_open_trade_count?: number;
    raw_forced_open_trade_count?: number;
    excluded_trade_count?: number;
    training_trade_count?: number;
  } | null;
}

type FeedFilter = 'open' | 'win' | 'loss';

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

export default function LiveTradeFeed({ trades, metrics }: Props) {
  const [filter, setFilter] = useState<FeedFilter>('open');
  const ledgerTrades = useMemo(
    () => trades.filter((trade) => trade.outcome !== 'cancelled'),
    [trades],
  );
  const summary = useMemo(() => {
    const closed = ledgerTrades.filter((trade) => trade.outcome === 'win' || trade.outcome === 'loss');
    const open = ledgerTrades.filter((trade) => !trade.outcome || trade.outcome === 'unknown');
    const wins = closed.filter((trade) => trade.outcome === 'win').length;
    const losses = closed.filter((trade) => trade.outcome === 'loss').length;
    return { closed: closed.length, open: open.length, wins, losses };
  }, [ledgerTrades]);
  const visibleTrades = useMemo(() => {
    if (filter === 'open') {
      return ledgerTrades.filter((trade) => !trade.outcome || trade.outcome === 'unknown');
    }
    if (filter === 'win') {
      return ledgerTrades.filter((trade) => trade.outcome === 'win');
    }
    if (filter === 'loss') {
      return ledgerTrades.filter((trade) => trade.outcome === 'loss');
    }
    return ledgerTrades;
  }, [filter, ledgerTrades]);
  const totalClosed = metrics?.trade_count ?? 0;
  const totalWins = metrics?.wins ?? 0;
  const totalLosses = metrics?.losses ?? 0;
  const totalWinRate = metrics?.win_rate ?? 0;
  const rawTradeCount = metrics?.raw_trade_count ?? ledgerTrades.length;
  const rawOpenTradeCount = metrics?.raw_open_trade_count ?? summary.open;
  const rawValidOpenTradeCount = metrics?.raw_valid_open_trade_count ?? summary.open;
  const rawForcedOpenTradeCount = metrics?.raw_forced_open_trade_count ?? 0;
  const excludedTradeCount = metrics?.excluded_trade_count ?? 0;
  const trainingTradeCount = metrics?.training_trade_count ?? totalClosed;

  return (
    <div className="card flex flex-col h-full">
      <div className="flex items-start gap-2 mb-3">
        <Zap size={16} className="mt-0.5 text-[var(--yellow)]" />

        <div>
          <h2 className="text-sm font-semibold text-[var(--text-primary)] uppercase tracking-wider">
            Trade Ledger
          </h2>
          <p className="mt-0.5 text-[10px] text-[var(--text-muted)]">
            Recent open, win, and loss trades. Reconciliation rows are hidden.
          </p>
        </div>

        <span className="ml-auto text-[10px] badge-blue px-2 py-0.5 rounded-full whitespace-nowrap">
          {ledgerTrades.length} visible
        </span>
      </div>

      <div className="mb-3 grid grid-cols-3 gap-2 text-[10px]">
        <div className="rounded-md border border-[var(--border)] bg-[var(--bg-secondary)] px-2 py-2">
          <div className="flex items-center gap-1 text-[var(--text-muted)]">
            <Clock3 size={11} /> Open
          </div>
          <div className="mt-1 font-mono text-sm text-[var(--text-primary)]">{summary.open}</div>
        </div>
        <div className="rounded-md border border-[var(--border)] bg-[var(--bg-secondary)] px-2 py-2">
          <div className="flex items-center gap-1 text-emerald-400">
            <CheckCircle2 size={11} /> Wins
          </div>
          <div className="mt-1 font-mono text-sm text-[var(--text-primary)]">{summary.wins}</div>
        </div>
        <div className="rounded-md border border-[var(--border)] bg-[var(--bg-secondary)] px-2 py-2">
          <div className="flex items-center gap-1 text-red-400">
            <XCircle size={11} /> Losses
          </div>
          <div className="mt-1 font-mono text-sm text-[var(--text-primary)]">{summary.losses}</div>
        </div>
      </div>

      <div className="mb-3 rounded-md border border-[var(--border)] bg-[var(--bg-secondary)] px-3 py-2">
        <div className="flex items-center justify-between gap-3 text-[10px]">
          <span className="uppercase tracking-wider text-[var(--text-muted)]">Valid settled trades</span>
          <span className="font-mono text-[var(--text-primary)]">
            {totalClosed} closed · {(totalWinRate * 100).toFixed(1)}% WR
          </span>
        </div>
        <div className="mt-1 flex items-center justify-between gap-3 text-[10px] text-[var(--text-muted)]">
          <span>Raw rows {rawTradeCount}</span>
          <span>Training {trainingTradeCount} · Excluded {excludedTradeCount}</span>
        </div>
        {rawOpenTradeCount !== rawValidOpenTradeCount && (
          <div className="mt-1 text-[10px] text-[var(--text-muted)]">
            Open shown {rawValidOpenTradeCount}; hidden old test-open rows {rawForcedOpenTradeCount}
          </div>
        )}
      </div>

      <div className="mb-3 flex rounded-md border border-[var(--border)] bg-[var(--bg-secondary)] p-1">
        {([
          ['open', `Open ${summary.open}`],
          ['win', `Win ${summary.wins}`],
          ['loss', `Loss ${summary.losses}`],
        ] as const).map(([key, label]) => (
          <button
            key={key}
            onClick={() => setFilter(key)}
            className={`min-w-0 flex-1 rounded px-2 py-1 text-[10px] font-mono transition-colors ${
              filter === key
                ? 'bg-[var(--blue)] text-white'
                : 'text-[var(--text-muted)] hover:text-[var(--text-primary)]'
            }`}
          >
            {label}
          </button>
        ))}
      </div>

      <div className="flex-1 overflow-y-auto space-y-2 pr-1" style={{ maxHeight: 320 }}>
        {visibleTrades.length === 0 ? (
          <div
            className="flex items-center justify-center h-24 rounded-lg text-xs text-[var(--text-muted)]"
            style={{
              background: 'var(--bg-secondary)',
              border: '1px dashed var(--border)',
            }}
          >
            No matching trades...
          </div>
        ) : (
          visibleTrades.map((t, i) => {
            const entryPrice = t.price ?? t.entry_price;
            const tradeKey = buildTradeKey(t, i);
            const isClosed = t.outcome === 'win' || t.outcome === 'loss';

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
                    <span
                      className={`text-[10px] px-1.5 py-0.5 rounded font-mono ${
                        t.outcome === 'win'
                          ? 'badge-green'
                          : t.outcome === 'loss'
                            ? 'badge-red'
                            : 'badge-blue'
                      }`}
                    >
                      {isClosed ? t.outcome?.toUpperCase() : 'OPEN'}
                    </span>
                    {isClosed && <ExitReasonBadge reason={t.exit_reason} label={t.exit_label} />}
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

                  {isClosed && (
                    <div>
                      <span className="text-[var(--text-muted)]">Exit </span>
                      <span className="text-[var(--text-primary)] font-mono">
                        {fmtPrice(t.exit_price)}
                      </span>
                    </div>
                  )}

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

                  {(t.close_source || (t.fees ?? 0) !== 0 || (t.funding ?? 0) !== 0) && (
                    <div className="col-span-3 flex flex-wrap gap-x-3 gap-y-1 text-[10px]">
                      {t.close_source && (
                        <span>
                          <span className="text-[var(--text-muted)]">Settle </span>
                          <span className="font-mono text-[var(--text-primary)]">
                            {t.close_source}
                          </span>
                        </span>
                      )}
                      {(t.fees ?? 0) !== 0 && (
                        <span>
                          <span className="text-[var(--text-muted)]">Fees </span>
                          <span className="font-mono text-red-300">
                            {Number(t.fees).toFixed(4)}
                          </span>
                        </span>
                      )}
                      {(t.funding ?? 0) !== 0 && (
                        <span>
                          <span className="text-[var(--text-muted)]">Funding </span>
                          <span className={`font-mono ${pnlColor(t.funding ?? 0)}`}>
                            {(t.funding ?? 0) > 0 ? '+' : ''}{Number(t.funding).toFixed(4)}
                          </span>
                        </span>
                      )}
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
