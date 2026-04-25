'use client';

import React from 'react';
import {
  AreaChart, Area, XAxis, YAxis, CartesianGrid,
  Tooltip, ResponsiveContainer, ReferenceLine,
} from 'recharts';
import { TrendingUp, TrendingDown, Activity, Target, BarChart2, AlertTriangle } from 'lucide-react';
import { fmtPnl, fmtPct, fmtTime, pnlColor } from '@/lib/utils';

interface Metrics {
  total_pnl: number;
  win_rate: number;
  trade_count: number;
  wins: number;
  losses: number;
  max_drawdown: number;
  equity_curve?: { timestamp: number; equity: number }[];
}

interface Props {
  metrics: Metrics | null;
  balance: { equity?: number; available?: number } | null;
}

const CustomTooltip = ({ active, payload, label }: any) => {
  if (!active || !payload?.length) return null;
  const val = payload[0]?.value ?? 0;
  return (
    <div className="card text-xs px-3 py-2">
      <p className="text-[var(--text-muted)]">{fmtTime(label)}</p>
      <p className={pnlColor(val)}>{fmtPnl(val)}</p>
    </div>
  );
};

export default function PerformanceDashboard({ metrics, balance }: Props) {
  const pnl = metrics?.total_pnl ?? 0;
  const winRate = metrics?.win_rate ?? 0;
  const tradeCount = metrics?.trade_count ?? 0;
  const maxDD = metrics?.max_drawdown ?? 0;
  const curve = metrics?.equity_curve ?? [];

  const stats = [
    {
      label: 'Total PnL',
      value: fmtPnl(pnl),
      icon: pnl >= 0 ? TrendingUp : TrendingDown,
      color: pnlColor(pnl),
      bg: pnl >= 0 ? 'badge-green' : 'badge-red',
    },
    {
      label: 'Win Rate',
      value: `${(winRate * 100).toFixed(1)}%`,
      icon: Target,
      color: winRate >= 0.55 ? 'text-emerald-400' : winRate >= 0.45 ? 'text-yellow-400' : 'text-red-400',
      bg: winRate >= 0.5 ? 'badge-green' : 'badge-red',
    },
    {
      label: 'Trades',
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
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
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

      {/* Equity Curve */}
      {curve.length > 1 ? (
        <div>
          <p className="text-[10px] text-[var(--text-muted)] uppercase tracking-wider mb-2">Equity Curve</p>
          <div style={{ height: 120 }}>
            <ResponsiveContainer width="100%" height="100%">
              <AreaChart data={curve} margin={{ top: 4, right: 4, left: -20, bottom: 0 }}>
                <defs>
                  <linearGradient id="eqGrad" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="5%"  stopColor={pnl >= 0 ? '#00e06a' : '#ff4466'} stopOpacity={0.3} />
                    <stop offset="95%" stopColor={pnl >= 0 ? '#00e06a' : '#ff4466'} stopOpacity={0} />
                  </linearGradient>
                </defs>
                <CartesianGrid strokeDasharray="3 3" stroke="var(--border)" vertical={false} />
                <XAxis dataKey="timestamp" hide />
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
