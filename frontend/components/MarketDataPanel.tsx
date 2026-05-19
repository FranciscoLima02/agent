'use client';

import React from 'react';
import { LineChart, Line, XAxis, YAxis, Tooltip, ResponsiveContainer, CartesianGrid } from 'recharts';
import { Globe, TrendingUp, TrendingDown, Wifi, WifiOff, Route } from 'lucide-react';
import { fmtPrice, fmtTime } from '@/lib/utils';

interface Signal {
  signal: string;
  bullish_score: number;
  bearish_score: number;
  strength: number;
  reasons: string[];
  features: Record<string, any>;
}

interface MarketState {
  symbol: string;
  price: number;
  change_24h: number;
  volume_24h: number;
}

interface Props {
  market: MarketState | null;
  signal: Signal | null;
  strategy?: {
    strategy: string;
    confidence: number;
    reason: string;
    params?: Record<string, any>;
    scores?: Record<string, number>;
    regime?: Record<string, number>;
    dry_run?: boolean;
  } | null;
  priceHistory: { timestamp: number; price: number }[];
  connected: boolean;
}

const CustomTooltip = ({ active, payload }: any) => {
  if (!active || !payload?.length) return null;
  return (
    <div className="card text-xs px-3 py-2">
      <p className="text-[var(--text-muted)]">{fmtTime(payload[0].payload.timestamp)}</p>
      <p className="text-[var(--text-primary)] font-mono">{fmtPrice(payload[0].value, 4)}</p>
    </div>
  );
};

function SignalBar({ label, value, color }: { label: string; value: number; color: string }) {
  return (
    <div className="space-y-1">
      <div className="flex justify-between text-[10px]">
        <span className="text-[var(--text-muted)]">{label}</span>
        <span style={{ color }}>{(value * 100).toFixed(1)}%</span>
      </div>
      <div className="h-1 rounded-full overflow-hidden" style={{ background: 'var(--bg-primary)' }}>
        <div className="h-full rounded-full" style={{ width: `${(value * 100).toFixed(1)}%`, background: color }} />
      </div>
    </div>
  );
}

export default function MarketDataPanel({ market, signal, strategy, priceHistory, connected }: Props) {
  const change = market?.change_24h ?? 0;
  const isUp = change >= 0;

  const indicators = signal?.features ? [
    { k: 'RSI',     v: signal.features.rsi?.toFixed(1) },
    { k: 'MACD',    v: signal.features.macd_hist?.toFixed(4) },
    { k: 'Vol ×',   v: signal.features.volume_ratio?.toFixed(2) },
    { k: 'ATR%',    v: ((signal.features.atr_pct ?? 0) * 100).toFixed(3) + '%' },
    { k: 'VWAP',    v: fmtPrice(signal.features.vwap, 2) },
    { k: 'Momen',   v: signal.features.momentum?.toFixed(3) },
  ] : [];

  return (
    <div className="card space-y-4">
      <div className="flex items-center gap-2">
        <Globe size={16} className="text-[var(--blue)]" />
        <h2 className="text-sm font-semibold text-[var(--text-primary)] uppercase tracking-wider">
          Market Data
        </h2>
        <span className="ml-auto">
          {connected
            ? <span className="badge-green text-[10px] px-2 py-0.5 rounded-full flex items-center gap-1"><Wifi size={9}/>WS</span>
            : <span className="badge-red  text-[10px] px-2 py-0.5 rounded-full flex items-center gap-1"><WifiOff size={9}/>DC</span>
          }
        </span>
      </div>

      {market && (
        <div className="flex items-end justify-between">
          <div>
            <p className="text-xs text-[var(--text-muted)] mb-0.5">{market.symbol}</p>
            <p className="text-2xl font-bold font-mono text-[var(--text-primary)]">
              {fmtPrice(market.price, 2)}
            </p>
            <p className={`text-xs font-mono flex items-center gap-1 ${isUp ? 'text-emerald-400' : 'text-red-400'}`}>
              {isUp ? <TrendingUp size={11}/> : <TrendingDown size={11}/>}
              {isUp ? '+' : ''}{(change * 100).toFixed(2)}% 24h
            </p>
          </div>
          {market.volume_24h > 0 && (
            <div className="text-right">
              <p className="text-[10px] text-[var(--text-muted)]">24h Vol</p>
              <p className="text-xs font-mono text-[var(--text-primary)]">
                {(market.volume_24h / 1e6).toFixed(2)}M
              </p>
            </div>
          )}
        </div>
      )}

      {/* Mini price chart */}
      {priceHistory.length > 2 && (
        <div style={{ height: 80 }}>
          <ResponsiveContainer width="100%" height="100%">
            <LineChart data={priceHistory} margin={{ top: 2, right: 2, left: -30, bottom: 0 }}>
              <CartesianGrid strokeDasharray="2 2" stroke="var(--border)" vertical={false} />
              <XAxis dataKey="timestamp" hide />
              <YAxis tick={{ fontSize: 9, fill: 'var(--text-muted)' }} domain={['auto', 'auto']} />
              <Tooltip content={<CustomTooltip />} />
              <Line
                type="monotone"
                dataKey="price"
                stroke={isUp ? 'var(--green)' : 'var(--red)'}
                strokeWidth={1.5}
                dot={false}
                isAnimationActive={false}
              />
            </LineChart>
          </ResponsiveContainer>
        </div>
      )}

      {/* Signal */}
      {strategy && (
        <div className="space-y-2 rounded-lg border border-[var(--border)] bg-[var(--bg-secondary)] p-3">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <Route size={13} className="text-[var(--purple)]" />
              <p className="text-[10px] text-[var(--text-muted)] uppercase tracking-wider">
                Strategy Regime
              </p>
            </div>
            <div className="flex items-center gap-1">
              {strategy.dry_run && (
                <span className="badge-yellow rounded px-1.5 py-0.5 text-[9px]">DRY</span>
              )}
              <span className={`rounded-full px-2 py-0.5 text-xs font-bold ${
                strategy.strategy === 'cash' ? 'badge-yellow' :
                strategy.strategy === 'momentum' ? 'badge-green' :
                strategy.strategy === 'funding_arb' ? 'badge-purple' : 'badge-blue'
              }`}>
                {strategy.strategy.toUpperCase()}
              </span>
            </div>
          </div>

          <div className="grid grid-cols-3 gap-2 text-center">
            {(['momentum', 'grid', 'funding_arb'] as const).map((key) => (
              <div key={key} className="rounded border border-[var(--border)] bg-[var(--bg-primary)] px-2 py-1.5">
                <p className="text-[9px] uppercase text-[var(--text-muted)]">
                  {key.replace('_', ' ')}
                </p>
                <p className="mt-0.5 font-mono text-[11px] text-[var(--text-primary)]">
                  {strategy.scores?.[key] ?? 0}
                </p>
              </div>
            ))}
          </div>

          <p className="text-[10px] text-[var(--text-muted)]">
            {strategy.reason}
          </p>

          {strategy.regime && (
            <div className="flex flex-wrap gap-x-3 gap-y-1 text-[10px] text-[var(--text-muted)]">
              <span>ADX <span className="font-mono text-[var(--text-primary)]">{strategy.regime.adx_14?.toFixed?.(1) ?? '—'}</span></span>
              <span>ATR <span className="font-mono text-[var(--text-primary)]">{((strategy.regime.atr_pct ?? 0) * 100).toFixed(2)}%</span></span>
              <span>Vol <span className="font-mono text-[var(--text-primary)]">{strategy.regime.volume_surge?.toFixed?.(2) ?? '—'}x</span></span>
            </div>
          )}
        </div>
      )}

      {signal && (
        <div className="space-y-2">
          <div className="flex items-center justify-between">
            <p className="text-[10px] text-[var(--text-muted)] uppercase tracking-wider">Signal</p>
            <span className={`text-xs font-bold px-2 py-0.5 rounded-full ${
              signal.signal === 'long'  ? 'badge-green' :
              signal.signal === 'short' ? 'badge-red' : 'badge-blue'
            }`}>
              {signal.signal.toUpperCase()}
            </span>
          </div>
          <SignalBar label="Bullish" value={signal.bullish_score} color="var(--green)" />
          <SignalBar label="Bearish" value={signal.bearish_score} color="var(--red)" />

          {signal.reasons.length > 0 && (
            <div className="space-y-0.5 mt-1">
              {signal.reasons.slice(0, 3).map((r, i) => (
                <p key={i} className="text-[10px] text-[var(--text-muted)] truncate">• {r}</p>
              ))}
            </div>
          )}
        </div>
      )}

      {/* Indicator grid */}
      {indicators.length > 0 && (
        <div className="grid grid-cols-3 gap-2">
          {indicators.map(({ k, v }) => (
            <div key={k} className="rounded p-2 text-center"
                 style={{ background: 'var(--bg-secondary)', border: '1px solid var(--border)' }}>
              <p className="text-[9px] text-[var(--text-muted)] uppercase">{k}</p>
              <p className="text-[11px] font-mono text-[var(--text-primary)] mt-0.5">{v ?? '—'}</p>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
