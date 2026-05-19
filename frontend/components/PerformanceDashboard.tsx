'use client';

import React, { useMemo } from 'react';
import {
  AreaChart, Area, XAxis, YAxis, CartesianGrid,
  Tooltip, ResponsiveContainer, ReferenceLine,
} from 'recharts';
import { TrendingUp, TrendingDown, Activity, Target, BarChart2, AlertTriangle } from 'lucide-react';
import { fmtPnl, pnlColor } from '@/lib/utils';

interface Metrics {
  total_pnl: number;
  live_total_pnl?: number;
  unrealised_pnl?: number;
  win_rate: number;
  trade_count: number;
  open_trade_count?: number;
  raw_trade_count?: number;
  raw_closed_trade_count?: number;
  raw_open_trade_count?: number;
  raw_valid_open_trade_count?: number;
  raw_forced_open_trade_count?: number;
  training_trade_count?: number;
  excluded_trade_count?: number;
  forced_trade_count?: number;
  quality_excluded_closed_count?: number;
  wins: number;
  losses: number;
  max_drawdown: number;
  equity_curve?: { timestamp: number; equity: number }[];
}

interface Props {
  metrics: Metrics | null;
  balance: { equity?: number; available?: number; unrealised_pnl?: number } | null;
}

const CustomTooltip = ({ active, payload, label }: any) => {
  if (!active || !payload?.length) return null;
  const val = payload[0]?.value ?? 0;
  return (
    <div className="card text-xs px-3 py-2">
      <p className="text-[var(--text-muted)]">{label}</p>
      <p className={pnlColor(val)}>{fmtPnl(val)}</p>
    </div>
  );
};

function formatDayLabel(ts: number): string {
  return new Date(ts * 1000).toLocaleDateString('en-US', {
    month: 'short',
    day: 'numeric',
  });
}

export default function PerformanceDashboard({ metrics, balance }: Props) {
  const realisedPnl = metrics?.total_pnl ?? 0;
  const unrealisedPnl = metrics?.unrealised_pnl ?? balance?.unrealised_pnl ?? 0;
  const pnl = metrics?.live_total_pnl ?? realisedPnl + unrealisedPnl;
  const winRate = metrics?.win_rate ?? 0;
  const tradeCount = metrics?.trade_count ?? 0;
  const openTradeCount = metrics?.open_trade_count ?? 0;
  const rawTradeCount = metrics?.raw_trade_count ?? tradeCount + openTradeCount;
  const rawClosedTradeCount = metrics?.raw_closed_trade_count ?? tradeCount;
  const rawOpenTradeCount = metrics?.raw_open_trade_count ?? openTradeCount;
  const rawValidOpenTradeCount = metrics?.raw_valid_open_trade_count ?? openTradeCount;
  const rawForcedOpenTradeCount = metrics?.raw_forced_open_trade_count ?? 0;
  const trainingTradeCount = metrics?.training_trade_count ?? tradeCount;
  const excludedTradeCount = metrics?.excluded_trade_count ?? Math.max(0, rawTradeCount - tradeCount - openTradeCount);
  const forcedTradeCount = metrics?.forced_trade_count ?? 0;
  const qualityExcludedClosedCount = metrics?.quality_excluded_closed_count ?? 0;
  const maxDD = metrics?.max_drawdown ?? 0;
  const curve = metrics?.equity_curve ?? [];
  const dailyCurve = useMemo(() => {
    const source = curve.length > 0
      ? [...curve, { timestamp: Date.now() / 1000, equity: pnl }]
      : [{ timestamp: Date.now() / 1000, equity: pnl }];

    const byDay = new Map<string, { timestamp: number; equity: number; label: string }>();
    source.forEach((point) => {
      const day = new Date(point.timestamp * 1000);
      const dayKey = `${day.getFullYear()}-${day.getMonth()}-${day.getDate()}`;
      byDay.set(dayKey, {
        timestamp: point.timestamp,
        equity: point.equity,
        label: formatDayLabel(point.timestamp),
      });
    });

    return Array.from(byDay.values()).sort((a, b) => a.timestamp - b.timestamp);
  }, [curve, pnl]);

  const stats = [
    {
      label: 'Total PnL',
      value: fmtPnl(pnl),
      icon: pnl >= 0 ? TrendingUp : TrendingDown,
      color: pnlColor(pnl),
      bg: pnl >= 0 ? 'badge-green' : 'badge-red',
    },
    {
      label: 'Unrealized',
      value: fmtPnl(unrealisedPnl),
      icon: Activity,
      color: pnlColor(unrealisedPnl),
      bg: unrealisedPnl >= 0 ? 'badge-green' : 'badge-red',
    },
    {
      label: 'Win Rate',
      value: `${(winRate * 100).toFixed(1)}%`,
      icon: Target,
      color: winRate >= 0.55 ? 'text-emerald-400' : winRate >= 0.45 ? 'text-yellow-400' : 'text-red-400',
      bg: winRate >= 0.5 ? 'badge-green' : 'badge-red',
    },
    {
      label: 'Closed Trades',
      value: tradeCount.toString(),
      icon: Activity,
      color: 'text-blue-400',
      bg: 'badge-blue',
    },
    {
      label: 'Max Drawdown',
      value: fmtPnl(maxDD),
      icon: AlertTriangle,
      color: 'text-yellow-400',
      bg: 'badge-yellow',
    },
  ];

  return (
    <div className="card space-y-4">
      <div className="flex items-center gap-2 mb-2">
        <BarChart2 size={16} className="text-[var(--green)]" />
        <h2 className="text-sm font-semibold text-[var(--text-primary)] uppercase tracking-wider">
          Performance
        </h2>
        {balance?.equity != null && (
          <span className="ml-auto text-xs text-[var(--text-muted)]">
            Equity: <span className="text-[var(--text-primary)]">{balance.equity.toFixed(2)} USDT</span>
          </span>
        )}
      </div>

      {/* Stat cards */}
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-5">
        {stats.map((s) => {
          const Icon = s.icon;
          return (
            <div key={s.label} className="rounded-lg p-3" style={{ background: 'var(--bg-secondary)', border: '1px solid var(--border)' }}>
              <div className="flex items-center gap-1.5 mb-1">
                <span className={`inline-flex p-1 rounded ${s.bg}`}>
                  <Icon size={11} />
                </span>
                <span className="text-[10px] text-[var(--text-muted)] uppercase tracking-wider">{s.label}</span>
              </div>
              <p className={`text-base font-bold font-mono ${s.color}`}>{s.value}</p>
            </div>
          );
        })}
      </div>

      {/* Win / Loss bar */}
      {tradeCount > 0 && (
        <div className="space-y-1">
          <div className="flex justify-between text-[10px] text-[var(--text-muted)]">
            <span>Wins: {metrics?.wins ?? 0}</span>
          <span>Losses: {metrics?.losses ?? 0}</span>
        </div>
          <div className="h-1.5 rounded-full overflow-hidden" style={{ background: 'var(--bg-secondary)' }}>
            <div
              className="h-full rounded-full transition-all duration-500"
              style={{
                width: `${(winRate * 100).toFixed(1)}%`,
                background: winRate >= 0.5
                  ? 'linear-gradient(90deg, var(--green), #00b855)'
                  : 'linear-gradient(90deg, #ff4466, #cc2244)',
              }}
            />
          </div>
        </div>
      )}
      {openTradeCount > 0 && (
        <div className="rounded-md border border-[var(--border)] bg-[var(--bg-secondary)] px-3 py-2">
          <div className="flex items-center justify-between gap-3 text-[10px] uppercase tracking-wider">
            <span className="text-[var(--text-muted)]">Unresolved entries</span>
            <span className="font-mono text-[var(--text-primary)]">{openTradeCount}</span>
          </div>
          <p className="mt-1 text-[10px] text-[var(--text-muted)]">
            These are still open or not settled, so they do not affect win rate yet.
          </p>
        </div>
      )}

      <div className="rounded-md border border-[var(--border)] bg-[var(--bg-secondary)] px-3 py-2">
        <div className="grid grid-cols-2 gap-2 text-[10px] sm:grid-cols-4">
          <DataQualityItem label="Raw rows" value={rawTradeCount} />
          <DataQualityItem label="Raw closed" value={rawClosedTradeCount} />
          <DataQualityItem label="Training valid" value={trainingTradeCount} tone="green" />
          <DataQualityItem label="Excluded" value={excludedTradeCount} tone={excludedTradeCount > 0 ? 'yellow' : 'muted'} />
        </div>
        {(forcedTradeCount > 0 || qualityExcludedClosedCount > 0) && (
          <p className="mt-2 text-[10px] text-[var(--text-muted)]">
            Excluded: {forcedTradeCount} forced/test rows ({rawForcedOpenTradeCount} old open),
            {' '}{qualityExcludedClosedCount} impossible historical closes.
          </p>
        )}
        {rawOpenTradeCount !== rawValidOpenTradeCount && (
          <p className="mt-1 text-[10px] text-[var(--text-muted)]">
            Real open rows: {rawValidOpenTradeCount}; raw open rows include old non-tradable test entries.
          </p>
        )}
      </div>

      {/* Realized PnL Curve */}
      {dailyCurve.length > 0 ? (
        <div>
          <p className="text-[10px] text-[var(--text-muted)] uppercase tracking-wider mb-2">Realized PnL Curve By Day</p>
          <div style={{ height: 120 }}>
            <ResponsiveContainer width="100%" height="100%">
              <AreaChart data={dailyCurve} margin={{ top: 4, right: 4, left: -20, bottom: 0 }}>
                <defs>
                  <linearGradient id="eqGrad" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="5%"  stopColor={pnl >= 0 ? '#00e06a' : '#ff4466'} stopOpacity={0.3} />
                    <stop offset="95%" stopColor={pnl >= 0 ? '#00e06a' : '#ff4466'} stopOpacity={0} />
                  </linearGradient>
                </defs>
                <CartesianGrid strokeDasharray="3 3" stroke="var(--border)" vertical={false} />
                <XAxis dataKey="label" tick={{ fontSize: 9, fill: 'var(--text-muted)' }} minTickGap={24} />
                <YAxis tick={{ fontSize: 9, fill: 'var(--text-muted)' }} />
                <Tooltip content={<CustomTooltip />} />
                <ReferenceLine y={0} stroke="var(--border)" strokeDasharray="3 3" />
                <Area
                  type="monotone"
                  dataKey="equity"
                  stroke={pnl >= 0 ? '#00e06a' : '#ff4466'}
                  strokeWidth={1.5}
                  fill="url(#eqGrad)"
                  dot={false}
                  isAnimationActive={false}
                />
              </AreaChart>
            </ResponsiveContainer>
          </div>
        </div>
      ) : (
        <div className="flex items-center justify-center h-20 rounded-lg text-xs text-[var(--text-muted)]"
             style={{ background: 'var(--bg-secondary)', border: '1px dashed var(--border)' }}>
          No trade history yet
        </div>
      )}
    </div>
  );
}

function DataQualityItem({
  label,
  value,
  tone = 'muted',
}: {
  label: string;
  value: number;
  tone?: 'muted' | 'green' | 'yellow';
}) {
  const toneClass = tone === 'green'
    ? 'text-emerald-400'
    : tone === 'yellow'
      ? 'text-yellow-400'
      : 'text-[var(--text-primary)]';

  return (
    <div>
      <div className="uppercase tracking-wider text-[var(--text-muted)]">{label}</div>
      <div className={`mt-1 font-mono text-sm ${toneClass}`}>{value}</div>
    </div>
  );
}
