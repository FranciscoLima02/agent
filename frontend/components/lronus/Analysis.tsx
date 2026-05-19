'use client';

import { Bar, BarChart, CartesianGrid, Cell, ReferenceLine, ResponsiveContainer, Scatter, ScatterChart, Tooltip, XAxis, YAxis } from 'recharts';
import { boolish, cardClass, money, netPnl, num, pct, type Trade } from './types';

type Props = {
  trades: Trade[];
};

const buckets = [
  { key: 'rr<2', label: 'RR < 2', test: (rr: number) => rr < 2 },
  { key: 'rr2-4', label: 'RR 2-4', test: (rr: number) => rr >= 2 && rr < 4 },
  { key: 'rr4-8', label: 'RR 4-8', test: (rr: number) => rr >= 4 && rr < 8 },
  { key: 'rr>=8', label: 'RR >= 8', test: (rr: number) => rr >= 8 },
];

function summarize(list: Trade[]) {
  const total = list.reduce((sum, trade) => sum + netPnl(trade), 0);
  const wins = list.filter((trade) => netPnl(trade) > 0).length;
  return {
    trades: list.length,
    winRate: list.length ? wins / list.length : 0,
    avg: list.length ? total / list.length : 0,
    total,
  };
}

export function Analysis({ trades }: Props) {
  const closed = trades.filter((trade) => String(trade.status ?? 'closed') !== 'open');
  const byExit = Object.entries(
    closed.reduce<Record<string, Trade[]>>((acc, trade) => {
      const key = trade.exit_reason ?? 'unknown';
      acc[key] = [...(acc[key] ?? []), trade];
      return acc;
    }, {}),
  ).map(([exit_reason, list]) => ({ exit_reason, avg: summarize(list).avg, total: summarize(list).total }));

  const scatter = closed.map((trade) => ({
    hold: num(trade.hold_minutes, num(trade.duration_seconds) / 60),
    pnl: netPnl(trade),
    symbol: trade.symbol,
  }));

  const histogram = Array.from({ length: 8 }, (_, index) => {
    const min = index * 0.5;
    const max = min + 0.5;
    return {
      bucket: `${min.toFixed(1)}-${max.toFixed(1)}`,
      mid: min + 0.25,
      count: closed.filter((trade) => {
        const ratio = num(trade.sl_atr_ratio_at_entry, Number.NaN);
        return Number.isFinite(ratio) && ratio >= min && ratio < max;
      }).length,
    };
  });

  const guardTrue = summarize(closed.filter((trade) => boolish(trade.sl_guard_triggered)));
  const guardFalse = summarize(closed.filter((trade) => !boolish(trade.sl_guard_triggered)));
  const rrRows = buckets.map((bucket) => {
    const list = closed.filter((trade) => bucket.test(num(trade.rr_at_entry, Number.NaN)));
    return { label: bucket.label, ...summarize(list) };
  });

  return (
    <section className="grid gap-3 xl:grid-cols-2">
      <div className={`${cardClass} rounded-lg p-4`}>
        <h2 className="mb-3 text-sm font-semibold text-zinc-100">Avg net PnL by exit reason</h2>
        <div className="h-60">
          <ResponsiveContainer width="100%" height="100%">
            <BarChart data={byExit}>
              <CartesianGrid stroke="#27272a" strokeDasharray="3 3" />
              <XAxis dataKey="exit_reason" stroke="#71717a" fontSize={11} interval={0} angle={-20} textAnchor="end" height={60} />
              <YAxis stroke="#71717a" fontSize={11} />
              <Tooltip contentStyle={{ background: '#09090b', border: '1px solid #27272a', color: '#e4e4e7' }} />
              <Bar dataKey="avg" radius={[4, 4, 0, 0]}>
                {byExit.map((item) => <Cell key={item.exit_reason} fill={item.avg >= 0 ? '#34d399' : '#fb7185'} />)}
              </Bar>
            </BarChart>
          </ResponsiveContainer>
        </div>
      </div>

      <div className={`${cardClass} rounded-lg p-4`}>
        <h2 className="mb-3 text-sm font-semibold text-zinc-100">Hold minutes x net PnL</h2>
        <div className="h-60">
          <ResponsiveContainer width="100%" height="100%">
            <ScatterChart>
              <CartesianGrid stroke="#27272a" strokeDasharray="3 3" />
              <XAxis type="number" dataKey="hold" name="hold" stroke="#71717a" fontSize={11} unit="m" />
              <YAxis type="number" dataKey="pnl" name="pnl" stroke="#71717a" fontSize={11} />
              <Tooltip cursor={{ strokeDasharray: '3 3' }} contentStyle={{ background: '#09090b', border: '1px solid #27272a', color: '#e4e4e7' }} />
              <Scatter data={scatter} fill="#22d3ee" />
            </ScatterChart>
          </ResponsiveContainer>
        </div>
      </div>

      <div className={`${cardClass} rounded-lg p-4`}>
        <h2 className="mb-3 text-sm font-semibold text-zinc-100">SL/ATR ratio distribution</h2>
        <div className="h-60">
          <ResponsiveContainer width="100%" height="100%">
            <BarChart data={histogram}>
              <CartesianGrid stroke="#27272a" strokeDasharray="3 3" />
              <XAxis dataKey="bucket" stroke="#71717a" fontSize={11} />
              <YAxis stroke="#71717a" fontSize={11} />
              <Tooltip contentStyle={{ background: '#09090b', border: '1px solid #27272a', color: '#e4e4e7' }} />
              <ReferenceLine x="1.5-2.0" stroke="#fbbf24" label={{ value: '1.8 guard', fill: '#fbbf24', fontSize: 11 }} />
              <Bar dataKey="count" fill="#fbbf24" radius={[4, 4, 0, 0]} />
            </BarChart>
          </ResponsiveContainer>
        </div>
      </div>

      <div className={`${cardClass} rounded-lg p-4`}>
        <h2 className="mb-3 text-sm font-semibold text-zinc-100">SL guard A/B</h2>
        <div className="grid gap-3 md:grid-cols-2">
          {[
            ['Guard true', guardTrue],
            ['Guard false', guardFalse],
          ].map(([label, stats]) => (
            <div key={label as string} className="rounded border border-zinc-800 bg-zinc-950 p-3">
              <div className="text-xs uppercase tracking-[0.16em] text-zinc-500">{label as string}</div>
              <div className="mt-3 grid grid-cols-2 gap-2 text-xs">
                <span className="text-zinc-500">Trades</span><span className="text-right font-mono text-zinc-100">{(stats as ReturnType<typeof summarize>).trades}</span>
                <span className="text-zinc-500">Win rate</span><span className="text-right font-mono text-zinc-100">{pct((stats as ReturnType<typeof summarize>).winRate)}</span>
                <span className="text-zinc-500">Avg PnL</span><span className="text-right font-mono text-zinc-100">{money((stats as ReturnType<typeof summarize>).avg)}</span>
                <span className="text-zinc-500">Total PnL</span><span className="text-right font-mono text-zinc-100">{money((stats as ReturnType<typeof summarize>).total)}</span>
              </div>
            </div>
          ))}
        </div>

        <div className="mt-4 overflow-hidden rounded border border-zinc-900">
          <table className="w-full text-left text-xs">
            <thead className="bg-zinc-950 text-zinc-500">
              <tr>
                {['RR bucket', 'Trades', 'Win rate', 'Avg PnL', 'Total PnL'].map((header) => <th key={header} className="px-3 py-2 font-medium">{header}</th>)}
              </tr>
            </thead>
            <tbody>
              {rrRows.map((row) => (
                <tr key={row.label} className="border-t border-zinc-900">
                  <td className="px-3 py-2 text-zinc-200">{row.label}</td>
                  <td className="px-3 py-2 font-mono text-zinc-300">{row.trades}</td>
                  <td className="px-3 py-2 font-mono text-zinc-300">{pct(row.winRate)}</td>
                  <td className="px-3 py-2 font-mono text-zinc-300">{money(row.avg)}</td>
                  <td className="px-3 py-2 font-mono text-zinc-300">{money(row.total)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </section>
  );
}

