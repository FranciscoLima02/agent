'use client';

import { Area, AreaChart, Bar, BarChart, CartesianGrid, Cell, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import { Activity, Percent, ShieldCheck, TrendingUp, Wallet } from 'lucide-react';
import { boolish, cardClass, money, netPnl, num, pct, pnlClass, shortTime, type EquityPoint, type ExecutionQualityResponse, type Metrics, type Position, type Trade } from './types';

type Props = {
  metrics: Metrics;
  trades: Trade[];
  positions: Position[];
  equity: EquityPoint[];
  pendingEntries?: number;
  loading?: boolean;
  executionQuality?: ExecutionQualityResponse | null;
};

const EXIT_COLORS: Record<string, string> = {
  stop_loss: '#fb7185',
  take_profit: '#34d399',
  break_even_protect: '#fbbf24',
  trailing_profit: '#22d3ee',
  kronos_manager_close: '#a78bfa',
};

function MetricCard({
  label,
  value,
  sub,
  tone,
  icon,
}: {
  label: string;
  value: string;
  sub?: string;
  tone?: 'good' | 'bad' | 'neutral';
  icon: React.ReactNode;
}) {
  const toneClass = tone === 'good' ? 'text-emerald-300' : tone === 'bad' ? 'text-rose-300' : 'text-zinc-100';
  return (
    <div className={`${cardClass} rounded-lg p-4`}>
      <div className="flex items-center justify-between text-xs uppercase tracking-[0.14em] text-zinc-500">
        <span>{label}</span>
        <span className="text-amber-300/80">{icon}</span>
      </div>
      <div className={`mt-3 font-mono text-2xl font-semibold tabular-nums ${toneClass}`}>{value}</div>
      {sub && <div className="mt-1 text-xs text-zinc-500">{sub}</div>}
    </div>
  );
}

export function Dashboard({ metrics, trades, positions, equity, pendingEntries = 0, loading, executionQuality }: Props) {
  const closed = trades.filter((trade) => String(trade.status ?? 'closed') !== 'open');
  const net = num(metrics.net_pnl, num(metrics.total_pnl, closed.reduce((sum, trade) => sum + netPnl(trade), 0)));
  const gross = num(metrics.gross_pnl, closed.reduce((sum, trade) => sum + num(trade.gross_pnl, netPnl(trade)), 0));
  const fees = num(metrics.fees, closed.reduce((sum, trade) => sum + Math.abs(num(trade.fees)), 0));
  const wins = num(metrics.wins, closed.filter((trade) => String(trade.outcome).toLowerCase() === 'win' || netPnl(trade) > 0).length);
  const losses = num(metrics.losses, closed.filter((trade) => String(trade.outcome).toLowerCase() === 'loss' || netPnl(trade) < 0).length);
  const winRate = num(metrics.win_rate, closed.length ? wins / closed.length : 0);
  const profitFactor = num(
    metrics.profit_factor,
    Math.abs(closed.filter((trade) => netPnl(trade) < 0).reduce((sum, trade) => sum + netPnl(trade), 0))
      ? closed.filter((trade) => netPnl(trade) > 0).reduce((sum, trade) => sum + netPnl(trade), 0) /
          Math.abs(closed.filter((trade) => netPnl(trade) < 0).reduce((sum, trade) => sum + netPnl(trade), 0))
      : 0,
  );
  const guardCount = closed.filter((trade) => boolish(trade.sl_guard_triggered)).length;
  const exitData = Object.entries(
    closed.reduce<Record<string, number>>((acc, trade) => {
      const key = trade.exit_reason ?? 'unknown';
      acc[key] = (acc[key] ?? 0) + 1;
      return acc;
    }, {}),
  )
    .map(([name, count]) => ({ name, count }))
    .sort((a, b) => b.count - a.count);

  const equityData =
    equity.length > 0
      ? equity.map((point, index) => ({
          label: shortTime(point.time ?? point.timestamp ?? index),
          pnl: num(point.cumulative_pnl, num(point.equity, num(point.pnl))),
        }))
      : closed.reduce<{ label: string; pnl: number }[]>((acc, trade, index) => {
          const previous = acc[index - 1]?.pnl ?? 0;
          acc.push({ label: shortTime(trade.closed_at ?? trade.created_at ?? trade.timestamp), pnl: previous + netPnl(trade) });
          return acc;
        }, []);
  const hasRenderableContent = closed.length > 0 || positions.length > 0 || pendingEntries > 0 || equityData.length > 0;
  const executionSummary = executionQuality?.summary;
  const executionSessionLabel = executionQuality?.session_id
    ? executionQuality.session_id.replace(/^session_/, '#')
    : null;

  return (
    <section className="space-y-4">
      {loading && !hasRenderableContent && (
        <div className="rounded-md border border-zinc-800/80 bg-zinc-950/60 px-3 py-2 text-xs text-zinc-500 transition-opacity">
          Syncing live snapshot...
        </div>
      )}

      <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-5">
        <MetricCard label="Net PnL" value={money(net)} sub={`Gross ${money(gross)} · Fees ${money(-fees)}`} tone={net >= 0 ? 'good' : 'bad'} icon={<Wallet size={16} />} />
        <MetricCard label="Profit factor" value={profitFactor.toFixed(2)} sub={profitFactor >= 1 ? 'healthy edge' : 'below breakeven'} tone={profitFactor >= 1 ? 'good' : 'bad'} icon={<TrendingUp size={16} />} />
        <MetricCard label="Win rate" value={pct(winRate)} sub={`${wins} wins · ${losses} losses`} tone={winRate >= 0.5 ? 'good' : 'bad'} icon={<Percent size={16} />} />
        <MetricCard
          label={positions.length > 0 ? 'Open positions' : 'Active entries'}
          value={String(positions.length > 0 ? positions.length : pendingEntries)}
          sub={
            positions.length > 0
              ? (pendingEntries > 0 ? `${pendingEntries} pending entries waiting for fill` : 'updated through WebSocket')
              : (pendingEntries > 0 ? 'awaiting fills before positions open' : 'updated through WebSocket')
          }
          icon={<Activity size={16} />}
        />
        <MetricCard label="SL guard" value={`${guardCount}/${closed.length}`} sub={closed.length ? `${pct(guardCount / closed.length)} triggered` : 'waiting for trades'} tone="neutral" icon={<ShieldCheck size={16} />} />
      </div>

      {executionSummary && (
        <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-4">
          <div className={`${cardClass} rounded-lg p-4`}>
            <div className="flex items-center justify-between text-xs uppercase tracking-[0.14em] text-zinc-500">
              <span>Execution slippage</span>
              <span className="text-zinc-400">{executionSessionLabel ?? 'session'}</span>
            </div>
            <div className={`mt-3 font-mono text-2xl font-semibold tabular-nums ${
              executionSummary.avg_slippage_bps < 5 ? 'text-emerald-300' : executionSummary.avg_slippage_bps <= 15 ? 'text-amber-300' : 'text-rose-300'
            }`}>
              {executionSummary.avg_slippage_bps.toFixed(1)} bps
            </div>
            <div className="mt-1 text-xs text-zinc-500">Avg over {executionSummary.total_trades} closed trades</div>
          </div>

          <div className={`${cardClass} rounded-lg p-4`}>
            <div className="flex items-center justify-between text-xs uppercase tracking-[0.14em] text-zinc-500">
              <span>Partial fills</span>
              <span className="text-zinc-400">{executionSummary.avg_partial_fill_count.toFixed(2)} avg</span>
            </div>
            <div className={`mt-3 font-mono text-2xl font-semibold tabular-nums ${
              executionSummary.partial_fill_rate < 10 ? 'text-emerald-300' : executionSummary.partial_fill_rate <= 30 ? 'text-amber-300' : 'text-rose-300'
            }`}>
              {executionSummary.partial_fill_rate.toFixed(1)}%
            </div>
            <div className="mt-1 text-xs text-zinc-500">Trades with partial execution</div>
          </div>

          <div className={`${cardClass} rounded-lg p-4`}>
            <div className="flex items-center justify-between text-xs uppercase tracking-[0.14em] text-zinc-500">
              <span>Fill quality</span>
              <span className={`inline-flex h-2.5 w-2.5 rounded-full ${
                executionSummary.avg_fill_quality === 'real'
                  ? 'bg-emerald-400'
                  : executionSummary.avg_fill_quality === 'mixed'
                    ? 'bg-amber-400'
                    : 'bg-orange-400'
              }`} />
            </div>
            <div className="mt-3 font-mono text-2xl font-semibold capitalize tabular-nums text-zinc-100">
              {executionSummary.avg_fill_quality}
            </div>
            <div className="mt-1 text-xs text-zinc-500">
              WS {executionSummary.depth_source_breakdown.ws_realtime} · ATR {executionSummary.depth_source_breakdown.atr_synthetic_depth} · EST {executionSummary.depth_source_breakdown.heuristic_fallback}
            </div>
          </div>

          <div className={`${cardClass} rounded-lg p-4`}>
            <div className="flex items-center justify-between text-xs uppercase tracking-[0.14em] text-zinc-500">
              <span>Net after costs</span>
              <span className="text-zinc-400">fees + funding</span>
            </div>
            <div className={`mt-3 font-mono text-2xl font-semibold tabular-nums ${executionSummary.net_pnl_after_costs >= 0 ? 'text-emerald-300' : 'text-rose-300'}`}>
              {money(executionSummary.net_pnl_after_costs)}
            </div>
            <div className="mt-1 text-xs text-zinc-500">
              Fees {money(-executionSummary.total_fees_paid)} · Funding {money(-executionSummary.total_funding_paid)}
            </div>
          </div>
        </div>
      )}

      <div className="grid gap-3 xl:grid-cols-[0.8fr_1.2fr]">
        <div className={`${cardClass} rounded-lg p-4`}>
          <div className="mb-3 flex items-center justify-between">
            <h2 className="text-sm font-semibold text-zinc-200">Exit reason distribution</h2>
            <span className="text-xs text-zinc-500">{closed.length} closed</span>
          </div>
          <div className="h-56">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={exitData} layout="vertical" margin={{ left: 8, right: 12 }}>
                <CartesianGrid stroke="#27272a" strokeDasharray="3 3" horizontal={false} />
                <XAxis type="number" stroke="#71717a" fontSize={11} />
                <YAxis dataKey="name" type="category" width={130} stroke="#a1a1aa" fontSize={11} />
                <Tooltip cursor={{ fill: 'rgba(251,191,36,0.06)' }} contentStyle={{ background: '#09090b', border: '1px solid #27272a', color: '#e4e4e7' }} />
                <Bar dataKey="count" radius={[0, 4, 4, 0]}>
                  {exitData.map((item) => (
                    <Cell key={item.name} fill={EXIT_COLORS[item.name] ?? '#71717a'} />
                  ))}
                </Bar>
              </BarChart>
            </ResponsiveContainer>
          </div>
        </div>

        <div className={`${cardClass} rounded-lg p-4`}>
          <div className="mb-3 flex items-center justify-between">
            <h2 className="text-sm font-semibold text-zinc-200">Equity curve</h2>
            <span className={`text-xs ${pnlClass(net)}`}>{money(net)}</span>
          </div>
          <div className="h-56">
            <ResponsiveContainer width="100%" height="100%">
              <AreaChart data={equityData}>
                <defs>
                  <linearGradient id="equityFill" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="5%" stopColor="#fbbf24" stopOpacity={0.3} />
                    <stop offset="95%" stopColor="#fbbf24" stopOpacity={0} />
                  </linearGradient>
                </defs>
                <CartesianGrid stroke="#27272a" strokeDasharray="3 3" />
                <XAxis dataKey="label" stroke="#71717a" fontSize={11} minTickGap={32} />
                <YAxis stroke="#71717a" fontSize={11} width={56} />
                <Tooltip contentStyle={{ background: '#09090b', border: '1px solid #27272a', color: '#e4e4e7' }} />
                <Area type="monotone" dataKey="pnl" stroke="#fbbf24" fill="url(#equityFill)" strokeWidth={2} />
              </AreaChart>
            </ResponsiveContainer>
          </div>
        </div>
      </div>
    </section>
  );
}
