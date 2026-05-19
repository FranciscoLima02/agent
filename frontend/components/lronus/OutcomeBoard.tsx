'use client';

import { useMemo, useState } from 'react';
import { boolish, cardClass, money, netPnl, num, pctValue, pnlClass, price, shortTime, sideOf, type Position, type Trade } from './types';

type Props = {
  positions: Position[];
  trades: Trade[];
  pendingEntries?: number;
};

type Tab = 'open' | 'loss' | 'win';

function holdLabel(trade: Trade): string {
  const hold = num(trade.hold_minutes, num(trade.duration_seconds) / 60);
  if (!hold) return '--';
  if (hold < 60) return `${hold.toFixed(0)}m`;
  return `${Math.floor(hold / 60)}h ${Math.round(hold % 60)}m`;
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

export function OutcomeBoard({ positions, trades, pendingEntries = 0 }: Props) {
  const [active, setActive] = useState<Tab>('open');
  const openTrades = useMemo(
    () => trades.filter((trade) => String(trade.status ?? '').toLowerCase() === 'open'),
    [trades],
  );
  const closed = useMemo(() => trades.filter((trade) => String(trade.status ?? 'closed') !== 'open'), [trades]);
  const losses = useMemo(() => closed.filter((trade) => String(trade.outcome).toLowerCase() === 'loss' || netPnl(trade) < 0), [closed]);
  const wins = useMemo(() => closed.filter((trade) => String(trade.outcome).toLowerCase() === 'win' || netPnl(trade) > 0), [closed]);

  const tabs: Array<{ key: Tab; label: string; count: number; tone: string }> = [
    { key: 'open', label: 'Open', count: positions.length || openTrades.length, tone: 'text-amber-200' },
    { key: 'loss', label: 'Loss', count: losses.length, tone: 'text-rose-300' },
    { key: 'win', label: 'Win', count: wins.length, tone: 'text-emerald-300' },
  ];

  const selectedTrades = active === 'loss' ? losses : wins;

  return (
    <section className={`${cardClass} rounded-lg`}>
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-zinc-800 px-4 py-3">
        <div>
          <h2 className="text-sm font-semibold text-zinc-100">Trades</h2>
          <p className="text-xs text-zinc-500">Apenas o estado que interessa: abertas, perdas e vitórias.</p>
        </div>
        <div className="flex rounded-md border border-zinc-800 bg-zinc-900 p-1">
          {tabs.map((tab) => (
            <button
              key={tab.key}
              className={`rounded px-4 py-1.5 text-sm font-medium transition ${
                active === tab.key ? 'bg-zinc-800 text-zinc-100' : 'text-zinc-500 hover:text-zinc-200'
              }`}
              onClick={() => setActive(tab.key)}
            >
              <span className={active === tab.key ? tab.tone : ''}>{tab.label}</span>
              <span className="ml-2 font-mono text-xs text-zinc-500">{tab.count}</span>
            </button>
          ))}
        </div>
      </div>

      {active === 'open' ? (
        <div className="p-4">
          {positions.length === 0 && openTrades.length === 0 ? (
            <div className="rounded-md border border-dashed border-zinc-800 py-12 text-center text-sm text-zinc-500">
              {pendingEntries > 0 ? `${pendingEntries} entradas pendentes; sem posicoes abertas ainda.` : 'Sem trades abertas.'}
            </div>
          ) : positions.length === 0 ? (
            <div className="space-y-3">
              <div className="rounded-md border border-amber-400/20 bg-amber-400/5 px-3 py-2 text-sm text-amber-100">
                {openTrades.length} entradas pendentes; a aguardar fill antes de virarem posicoes abertas.
              </div>
              <div className="overflow-auto rounded border border-zinc-900">
                <table className="w-full min-w-[900px] text-left text-xs">
                  <thead className="bg-zinc-950 text-zinc-500">
                    <tr>
                      {['Symbol', 'Side', 'Entry', 'Leverage', 'TP', 'SL', 'Status', 'Created'].map((header) => (
                        <th key={header} className="border-b border-zinc-800 px-3 py-2 font-medium">{header}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {openTrades.map((trade) => {
                      const side = sideOf(trade);
                      return (
                        <tr key={String(trade.id ?? trade.trade_id ?? `${trade.symbol}-${trade.timestamp}`)} className="border-b border-zinc-900 bg-zinc-950/30">
                          <td className="px-3 py-2 font-semibold text-zinc-100">{trade.symbol}</td>
                          <td className={side === 'long' ? 'px-3 py-2 text-emerald-300' : 'px-3 py-2 text-rose-300'}>{side.toUpperCase()}</td>
                          <td className="px-3 py-2 font-mono text-zinc-300">{price(trade.entry_price)}</td>
                          <td className="px-3 py-2 font-mono text-zinc-300">{num(trade.leverage)}x</td>
                          <td className="px-3 py-2 font-mono text-emerald-300">{price(trade.tp_price)}</td>
                          <td className="px-3 py-2 font-mono text-rose-300">{price(trade.sl_price)}</td>
                          <td className="px-3 py-2">
                            <span className="rounded bg-amber-400/10 px-2 py-1 text-amber-200">pending fill</span>
                          </td>
                          <td className="px-3 py-2 font-mono text-zinc-400">{shortTime(trade.timestamp)}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </div>
          ) : (
            <div className="overflow-auto rounded border border-zinc-900">
              <table className="w-full min-w-[900px] text-left text-xs">
                <thead className="bg-zinc-950 text-zinc-500">
                  <tr>
                    {['Symbol', 'Side', 'Progress', 'Entry', 'Mark', 'PnL', 'PnL %', 'Leverage', 'TP', 'SL', 'Guard'].map((header) => (
                      <th key={header} className="border-b border-zinc-800 px-3 py-2 font-medium">{header}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {positions.map((position) => {
                    const side = sideOf(position);
                    const entry = num(position.entry_price, num(position.avg_price));
                    const mark = num(position.mark_price, num(position.current_price, entry));
                    const pnl = num(position.unrealized_pnl, num(position.unrealised_pnl, num(position.pnl)));
                    const pnlPct = pctValue(position.pnl_pct, entry ? ((side === 'long' ? mark - entry : entry - mark) / entry) * 100 : 0);
                    const progress = tpProgress(position);
                    return (
                      <tr key={String(position.position_id ?? position.id ?? position.symbol)} className="border-b border-zinc-900 bg-zinc-950/30">
                        <td className="px-3 py-2 font-semibold text-zinc-100">{position.symbol}</td>
                        <td className={side === 'long' ? 'px-3 py-2 text-emerald-300' : 'px-3 py-2 text-rose-300'}>{side.toUpperCase()}</td>
                        <td className="min-w-[180px] px-3 py-2">
                          <div className="mb-1 flex justify-between font-mono text-[10px] text-zinc-500">
                            <span>Entry</span>
                            <span className={progress >= 70 ? 'text-emerald-300' : progress <= 25 ? 'text-rose-300' : 'text-amber-200'}>
                              {progress.toFixed(0)}%
                            </span>
                            <span>TP</span>
                          </div>
                          <div className="h-2 overflow-hidden rounded-full bg-zinc-900">
                            <div
                              className={`h-full rounded-full transition-all duration-500 ${side === 'long' ? 'bg-emerald-300' : 'bg-rose-300'}`}
                              style={{ width: `${Math.max(3, progress)}%` }}
                            />
                          </div>
                        </td>
                        <td className="px-3 py-2 font-mono text-zinc-300">{price(entry)}</td>
                        <td className="px-3 py-2 font-mono text-zinc-300">{price(mark)}</td>
                        <td className={`px-3 py-2 font-mono ${pnlClass(pnl)}`}>{money(pnl)}</td>
                        <td className={`px-3 py-2 font-mono ${pnlClass(pnlPct)}`}>{pnlPct.toFixed(2)}%</td>
                        <td className="px-3 py-2 font-mono text-zinc-300">{num(position.leverage)}x</td>
                        <td className="px-3 py-2 font-mono text-emerald-300">{price(position.tp_price)}</td>
                        <td className="px-3 py-2 font-mono text-rose-300">{price(position.sl_price)}</td>
                        <td className="px-3 py-2">{boolish(position.sl_guard_triggered) ? <span className="rounded bg-amber-400/10 px-2 py-1 text-amber-200">yes</span> : <span className="text-zinc-600">no</span>}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      ) : (
        <div className="p-4">
          {selectedTrades.length === 0 ? (
            <div className="rounded-md border border-dashed border-zinc-800 py-12 text-center text-sm text-zinc-500">
              Sem trades em {active === 'loss' ? 'loss' : 'win'}.
            </div>
          ) : (
            <div className="overflow-auto rounded border border-zinc-900">
              <table className="w-full min-w-[1000px] text-left text-xs">
                <thead className="bg-zinc-950 text-zinc-500">
                  <tr>
                    {['Time', 'Symbol', 'Side', 'Entry', 'Exit', 'Net PnL', 'Fees', 'Hold', 'RR', 'SL/ATR', 'Exit reason', 'Would hit TP'].map((header) => (
                      <th key={header} className="border-b border-zinc-800 px-3 py-2 font-medium">{header}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {selectedTrades.slice(0, 120).map((trade) => {
                    const side = sideOf(trade);
                    const net = netPnl(trade);
                    return (
                      <tr key={String(trade.id ?? trade.trade_id ?? `${trade.symbol}-${trade.closed_at}`)} className="border-b border-zinc-900 bg-zinc-950/30">
                        <td className="px-3 py-2 font-mono text-zinc-400">{shortTime(trade.closed_at ?? trade.timestamp)}</td>
                        <td className="px-3 py-2 font-semibold text-zinc-100">{trade.symbol}</td>
                        <td className={side === 'long' ? 'px-3 py-2 text-emerald-300' : 'px-3 py-2 text-rose-300'}>{side.toUpperCase()}</td>
                        <td className="px-3 py-2 font-mono text-zinc-300">{price(trade.entry_price)}</td>
                        <td className="px-3 py-2 font-mono text-zinc-300">{price(trade.exit_price)}</td>
                        <td className={`px-3 py-2 font-mono ${pnlClass(net)}`}>{money(net)}</td>
                        <td className="px-3 py-2 font-mono text-zinc-500">{money(-Math.abs(num(trade.fees)))}</td>
                        <td className="px-3 py-2 font-mono text-zinc-300">{holdLabel(trade)}</td>
                        <td className="px-3 py-2 font-mono text-zinc-300">{num(trade.rr_at_entry).toFixed(2)}</td>
                        <td className="px-3 py-2 font-mono text-zinc-300">{num(trade.sl_atr_ratio_at_entry).toFixed(2)}</td>
                        <td className="px-3 py-2 text-zinc-300">{trade.exit_reason ?? '--'}</td>
                        <td className="px-3 py-2">{boolish(trade.post_close_would_hit_tp) ? <span className="rounded bg-amber-400/10 px-2 py-1 text-amber-200">yes</span> : <span className="text-zinc-600">no</span>}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}
    </section>
  );
}
