'use client';

import { useMemo, useState } from 'react';
import { X } from 'lucide-react';
import { boolish, cardClass, money, netPnl, num, pctValue, pnlClass, price, sideOf, tradeKey, type Trade } from './types';

type Props = {
  trades: Trade[];
};

const fieldLabels: Array<keyof Trade> = [
  'symbol',
  'side',
  'entry_price',
  'exit_price',
  'size',
  'leverage',
  'pnl',
  'pnl_pct',
  'gross_pnl',
  'fees',
  'tp_price',
  'sl_price',
  'confidence',
  'signal_confidence',
  'rr_at_entry',
  'sl_atr_ratio_at_entry',
  'sl_guard_triggered',
  'sl_pct_original',
  'mfe_pct',
  'mae_pct',
  'post_close_would_hit_tp',
  'post_close_entry_timing_issue',
  'exit_reason',
  'outcome',
  'hold_minutes',
  'timeframe',
  'created_at',
  'closed_at',
];

export function TradeHistory({ trades }: Props) {
  const [exitReason, setExitReason] = useState('all');
  const [outcome, setOutcome] = useState('all');
  const [symbol, setSymbol] = useState('all');
  const [guard, setGuard] = useState('all');
  const [from, setFrom] = useState('');
  const [to, setTo] = useState('');
  const [selected, setSelected] = useState<Trade | null>(null);

  const symbols = useMemo(() => Array.from(new Set(trades.map((trade) => trade.symbol))).sort(), [trades]);
  const reasons = useMemo(() => Array.from(new Set(trades.map((trade) => trade.exit_reason ?? 'unknown'))).sort(), [trades]);

  const filtered = useMemo(() => {
    return trades.filter((trade) => {
      const closed = trade.closed_at ? new Date(trade.closed_at).getTime() : 0;
      if (exitReason !== 'all' && (trade.exit_reason ?? 'unknown') !== exitReason) return false;
      if (outcome !== 'all' && String(trade.outcome ?? (netPnl(trade) >= 0 ? 'win' : 'loss')).toLowerCase() !== outcome) return false;
      if (symbol !== 'all' && trade.symbol !== symbol) return false;
      if (guard !== 'all' && boolish(trade.sl_guard_triggered) !== (guard === 'true')) return false;
      if (from && closed && closed < new Date(from).getTime()) return false;
      if (to && closed && closed > new Date(to).getTime() + 86_399_999) return false;
      return true;
    });
  }, [exitReason, from, guard, outcome, symbol, to, trades]);

  return (
    <section className={`${cardClass} relative rounded-lg p-4`}>
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-sm font-semibold text-zinc-100">Closed trade history</h2>
          <p className="text-xs text-zinc-500">Filter by outcome, exit reason, symbol and SL guard.</p>
        </div>
        <div className="text-xs text-zinc-500">{filtered.length}/{trades.length} rows</div>
      </div>

      <div className="mb-4 grid gap-2 text-xs md:grid-cols-3 xl:grid-cols-6">
        <select className="rounded border border-zinc-800 bg-zinc-950 px-2 py-2 text-zinc-200" value={exitReason} onChange={(event) => setExitReason(event.target.value)}>
          <option value="all">All exits</option>
          {reasons.map((reason) => <option key={reason} value={reason}>{reason}</option>)}
        </select>
        <select className="rounded border border-zinc-800 bg-zinc-950 px-2 py-2 text-zinc-200" value={outcome} onChange={(event) => setOutcome(event.target.value)}>
          <option value="all">All outcomes</option>
          <option value="win">Win</option>
          <option value="loss">Loss</option>
        </select>
        <select className="rounded border border-zinc-800 bg-zinc-950 px-2 py-2 text-zinc-200" value={symbol} onChange={(event) => setSymbol(event.target.value)}>
          <option value="all">All symbols</option>
          {symbols.map((item) => <option key={item} value={item}>{item}</option>)}
        </select>
        <select className="rounded border border-zinc-800 bg-zinc-950 px-2 py-2 text-zinc-200" value={guard} onChange={(event) => setGuard(event.target.value)}>
          <option value="all">Guard any</option>
          <option value="true">Guard true</option>
          <option value="false">Guard false</option>
        </select>
        <input className="rounded border border-zinc-800 bg-zinc-950 px-2 py-2 text-zinc-200" type="date" value={from} onChange={(event) => setFrom(event.target.value)} />
        <input className="rounded border border-zinc-800 bg-zinc-950 px-2 py-2 text-zinc-200" type="date" value={to} onChange={(event) => setTo(event.target.value)} />
      </div>

      <div className="max-h-[560px] overflow-auto rounded border border-zinc-900">
        <table className="w-full min-w-[1100px] border-collapse text-left text-xs">
          <thead className="sticky top-0 z-10 bg-zinc-950 text-zinc-500">
            <tr>
              {['Symbol', 'Side', 'Entry', 'Exit', 'PnL', 'PnL %', 'Fees', 'Net PnL', 'Hold', 'RR', 'SL/ATR', 'Exit reason', 'Guard'].map((header) => (
                <th key={header} className="border-b border-zinc-800 px-3 py-2 font-medium">{header}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {filtered.map((trade) => {
              const net = netPnl(trade);
              const rowTone = net >= 0 ? 'border-l-emerald-400/70' : 'border-l-rose-400/70';
              return (
                <tr key={tradeKey(trade)} onClick={() => setSelected(trade)} className={`cursor-pointer border-l-2 ${rowTone} border-b border-zinc-900 bg-zinc-950/30 hover:bg-zinc-900/70`}>
                  <td className="px-3 py-2 font-semibold text-zinc-100">{trade.symbol}</td>
                  <td className={sideOf(trade) === 'long' ? 'px-3 py-2 text-emerald-300' : 'px-3 py-2 text-rose-300'}>{sideOf(trade).toUpperCase()}</td>
                  <td className="px-3 py-2 font-mono text-zinc-300">{price(trade.entry_price)}</td>
                  <td className="px-3 py-2 font-mono text-zinc-300">{price(trade.exit_price)}</td>
                  <td className={`px-3 py-2 font-mono ${pnlClass(trade.gross_pnl ?? trade.pnl)}`}>{money(num(trade.gross_pnl, num(trade.pnl)))}</td>
                  <td className={`px-3 py-2 font-mono ${pnlClass(pctValue(trade.pnl_pct))}`}>{pctValue(trade.pnl_pct).toFixed(2)}%</td>
                  <td className="px-3 py-2 font-mono text-zinc-500">{money(-Math.abs(num(trade.fees)))}</td>
                  <td className={`px-3 py-2 font-mono ${pnlClass(net)}`}>{money(net)}</td>
                  <td className="px-3 py-2 font-mono text-zinc-300">{num(trade.hold_minutes, num(trade.duration_seconds) / 60).toFixed(1)}m</td>
                  <td className="px-3 py-2 font-mono text-zinc-300">{num(trade.rr_at_entry).toFixed(2)}</td>
                  <td className="px-3 py-2 font-mono text-zinc-300">{num(trade.sl_atr_ratio_at_entry).toFixed(2)}</td>
                  <td className="px-3 py-2 text-zinc-300">{trade.exit_reason ?? '--'}</td>
                  <td className="px-3 py-2">{boolish(trade.sl_guard_triggered) ? <span className="rounded bg-amber-400/10 px-2 py-1 text-amber-200">true</span> : <span className="text-zinc-600">false</span>}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {selected && (
        <aside className="fixed inset-y-0 right-0 z-40 w-full max-w-xl border-l border-zinc-800 bg-zinc-950 p-5 shadow-2xl">
          <div className="mb-4 flex items-center justify-between">
            <div>
              <h3 className="text-lg font-semibold text-zinc-100">{selected.symbol}</h3>
              <p className="text-xs text-zinc-500">Complete trade record</p>
            </div>
            <button className="rounded border border-zinc-800 p-2 text-zinc-400 hover:text-zinc-100" onClick={() => setSelected(null)} aria-label="Close trade drawer">
              <X size={16} />
            </button>
          </div>
          <div className="grid max-h-[calc(100vh-96px)] gap-2 overflow-auto text-xs">
            {fieldLabels.map((field) => (
              <div key={field} className="grid grid-cols-[210px_1fr] gap-3 rounded border border-zinc-900 bg-zinc-900/30 px-3 py-2">
                <span className="text-zinc-500">{field}</span>
                <span className="break-all font-mono text-zinc-200">
                  {field === 'pnl_pct' ? `${pctValue(selected[field]).toFixed(2)}%` : String(selected[field] ?? '--')}
                </span>
              </div>
            ))}
          </div>
        </aside>
      )}
    </section>
  );
}
