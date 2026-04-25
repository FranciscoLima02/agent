import { type ClassValue, clsx } from 'clsx';
import { twMerge } from 'tailwind-merge';

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

export function fmtPrice(v: number | undefined | null, decimals?: number): string {
  if (v == null || isNaN(v)) return '—';
  const abs = Math.abs(v);
  const dynamicDecimals = decimals ?? (
    abs >= 100 ? 2 :
    abs >= 1 ? 4 :
    abs >= 0.01 ? 6 :
    abs >= 0.0001 ? 8 :
    10
  );
  return v.toLocaleString('en-US', {
    minimumFractionDigits: dynamicDecimals,
    maximumFractionDigits: dynamicDecimals,
  });
}

export function fmtAmount(v: number | undefined | null, decimals = 6): string {
  if (v == null || isNaN(v)) return '—';
  return v.toLocaleString('en-US', {
    minimumFractionDigits: 0,
    maximumFractionDigits: decimals,
  });
}

export function fmtPct(v: number | undefined | null): string {
  if (v == null || isNaN(v)) return '—';
  const pct = (v * 100).toFixed(2);
  return `${v >= 0 ? '+' : ''}${pct}%`;
}

export function fmtPnl(v: number | undefined | null): string {
  if (v == null || isNaN(v)) return '—';
  const sign = v >= 0 ? '+' : '';
  return `${sign}${v.toFixed(4)} USDT`;
}

export function fmtTime(ts: number): string {
  if (!ts) return '—';
  return new Date(ts * 1000).toLocaleTimeString('en-US', {
    hour12: false,
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  });
}

export function fmtDateTime(ts: number): string {
  if (!ts) return '—';
  return new Date(ts * 1000).toLocaleString('en-US', {
    month: 'short', day: 'numeric',
    hour: '2-digit', minute: '2-digit', second: '2-digit',
    hour12: false,
  });
}

export function pnlColor(v: number | undefined | null): string {
  if (v == null) return 'text-gray-400';
  return v > 0 ? 'text-emerald-400' : v < 0 ? 'text-red-400' : 'text-gray-400';
}

export function confidenceColor(v: number): string {
  if (v >= 0.8) return 'text-emerald-400';
  if (v >= 0.6) return 'text-yellow-400';
  return 'text-red-400';
}
