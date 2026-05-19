'use client';

import { useEffect, useMemo, useRef, useState } from 'react';
import { Activity, ChevronDown, Crosshair, Gauge, Radar, Target } from 'lucide-react';
import {
  Cell,
  Legend,
  Line,
  LineChart,
  Pie,
  PieChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { api } from '@/lib/api';
import { cardClass, money, num, shortTime, type ExecutionQualityResponse, type ExecutionQualitySummary, type ExecutionQualityTrade, type PaperSessionSummary } from './types';

const EMPTY_SUMMARY: ExecutionQualitySummary = {
  total_trades: 0,
  avg_slippage_bps: 0,
  avg_fill_quality: 'mixed',
  partial_fill_rate: 0,
  depth_source_breakdown: {
    ws_realtime: 0,
    atr_synthetic_depth: 0,
    heuristic_fallback: 0,
  },
  avg_partial_fill_count: 0,
  total_fees_paid: 0,
  total_funding_paid: 0,
  net_pnl_after_costs: 0,
};

const DEPTH_LABELS: Record<string, string> = {
  ws_realtime: 'WS',
  atr_synthetic_depth: 'ATR',
  heuristic_fallback: 'EST',
};

const DEPTH_COLORS: Record<string, string> = {
  ws_realtime: '#34d399',
  atr_synthetic_depth: '#fbbf24',
  heuristic_fallback: '#fb923c',
};

const FILL_TONE: Record<string, string> = {
  real: 'bg-emerald-400',
  mixed: 'bg-amber-400',
  estimated: 'bg-orange-400',
};

function SlippageTooltip({ active, payload }: { active?: boolean; payload?: Array<{ payload: Record<string, unknown> }> }) {
  if (!active || !payload?.length) return null;
  const point = payload[0]?.payload ?? {};
  return (
    <div className="rounded-lg border border-zinc-800 bg-zinc-950/95 px-3 py-2 text-xs text-zinc-200 shadow-lg">
      <div className="font-mono text-zinc-100">{String(point.symbol ?? 'UNKNOWN')}</div>
      <div className="mt-1 text-zinc-400">{String(point.side ?? '--')}</div>
      <div className="mt-2 font-mono">{num(point.slippage_bps, 0).toFixed(2)} bps</div>
      <div className="text-zinc-400">{String(point.fill_quality ?? 'mixed')}</div>
    </div>
  );
}

function executionHash(payload: ExecutionQualityResponse): string {
  // PAPER_REALISM: FE_2 skip state churn when execution-quality payload is unchanged.
  return JSON.stringify({
    session_id: payload.session_id ?? null,
    summary: payload.summary,
    trades: payload.trades.map((trade) => [
      trade.trade_id,
      trade.symbol,
      trade.slippage_bps,
      trade.fill_quality,
      trade.depth_source,
      trade.partial_fill_count,
      trade.net_pnl,
      trade.closed_at,
    ]),
  });
}

function badgeClass(fillQuality?: string | null): string {
  if (fillQuality === 'real') return 'border border-emerald-500/30 bg-emerald-500/10 text-emerald-200';
  if (fillQuality === 'estimated') return 'border border-orange-500/30 bg-orange-500/10 text-orange-200';
  return 'border border-amber-500/30 bg-amber-500/10 text-amber-200';
}

function depthBadgeClass(depthSource?: string | null): string {
  if (depthSource === 'ws_realtime') return 'border border-sky-500/30 bg-sky-500/10 text-sky-200';
  if (depthSource === 'atr_synthetic_depth') return 'border border-amber-500/30 bg-amber-500/10 text-amber-200';
  return 'border border-zinc-700 bg-zinc-800/80 text-zinc-200';
}

function slippageTone(value: number): string {
  if (value < 5) return 'text-emerald-300';
  if (value <= 15) return 'text-amber-300';
  return 'text-rose-300';
}

function partialTone(value: number): string {
  if (value < 10) return 'text-emerald-300';
  if (value <= 30) return 'text-amber-300';
  return 'text-rose-300';
}

function depthStatus(summary: ExecutionQualitySummary): string {
  const total = Math.max(
    1,
    summary.depth_source_breakdown.ws_realtime
      + summary.depth_source_breakdown.atr_synthetic_depth
      + summary.depth_source_breakdown.heuristic_fallback,
  );
  const wsRatio = summary.depth_source_breakdown.ws_realtime / total;
  const fallbackRatio = summary.depth_source_breakdown.heuristic_fallback / total;
  if (wsRatio > 0.8) return 'Live feed active';
  if (fallbackRatio > 0.2) return 'Degraded mode';
  return 'Mixed feed';
}

function sessionOptionLabel(session: PaperSessionSummary): string {
  if (session.label?.trim()) return session.label.trim();
  const raw = session.session_id.replace(/^session_/, '');
  return `#${raw.length > 12 ? `${raw.slice(0, 12)}...` : raw}`;
}

function StatCard({
  label,
  value,
  tone,
  icon,
  sub,
  dot,
}: {
  label: string;
  value: string;
  tone?: string;
  icon: React.ReactNode;
  sub?: string;
  dot?: string;
}) {
  return (
    <div className={`${cardClass} rounded-lg p-4`}>
      <div className="flex items-center justify-between text-xs uppercase tracking-[0.14em] text-zinc-500">
        <span>{label}</span>
        <span className="text-amber-300/80">{icon}</span>
      </div>
      <div className="mt-3 flex items-center gap-2">
        {dot ? <span className={`h-2.5 w-2.5 rounded-full ${dot}`} /> : null}
        <div className={`font-mono text-2xl font-semibold tabular-nums ${tone ?? 'text-zinc-100'}`}>{value}</div>
      </div>
      {sub ? <div className="mt-1 text-xs text-zinc-500">{sub}</div> : null}
    </div>
  );
}

export function ExecutionQualityPanel() {
  const rootRef = useRef<HTMLElement | null>(null);
  const previousHashRef = useRef<string>('');
  const hasSuccessfulFetchRef = useRef(false);
  const [visible, setVisible] = useState(true);
  const [data, setData] = useState<ExecutionQualityResponse>({ summary: EMPTY_SUMMARY, trades: [] });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [lastUpdatedAt, setLastUpdatedAt] = useState<number | null>(null);
  const [elapsedSeconds, setElapsedSeconds] = useState(0);
  const [sessions, setSessions] = useState<PaperSessionSummary[]>([]);
  const [selectedSessionId, setSelectedSessionId] = useState<string | null>(null);
  const [menuOpen, setMenuOpen] = useState(false);
  const [paperStatusSessionId, setPaperStatusSessionId] = useState<string | null>(null);

  useEffect(() => {
    const node = rootRef.current;
    if (!node || typeof IntersectionObserver === 'undefined') return undefined;
    // PAPER_REALISM: FE_2 poll only while the panel is actually visible.
    const observer = new IntersectionObserver(
      ([entry]) => setVisible(entry.isIntersecting),
      { threshold: 0.15 },
    );
    observer.observe(node);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    if (!lastUpdatedAt) {
      setElapsedSeconds(0);
      return undefined;
    }
    const timer = window.setInterval(() => {
      setElapsedSeconds(Math.max(0, Math.floor((Date.now() - lastUpdatedAt) / 1000)));
    }, 1000);
    return () => window.clearInterval(timer);
  }, [lastUpdatedAt]);

  useEffect(() => {
    let mounted = true;
    const syncSessions = async () => {
      try {
        // PAPER_REALISM: SESSION_2 keep the selector aligned with the real operational paper session,
        // even after backend restarts or session repairs.
        const results = await Promise.allSettled([
          api.getPaperSessions(),
          api.getPaperStatus(),
        ]);
        if (!mounted) return;
        const sessionsResult = results[0].status === 'fulfilled' ? results[0].value as { sessions?: PaperSessionSummary[] } : {};
        const statusResult = results[1].status === 'fulfilled' ? results[1].value as { session_id?: string | null } : {};
        const nextSessions = Array.isArray(sessionsResult.sessions) ? sessionsResult.sessions : [];
        const liveSessionId = statusResult.session_id ? String(statusResult.session_id) : null;
        setPaperStatusSessionId(liveSessionId);
        setSessions(nextSessions);
        setSelectedSessionId((current) => {
          const currentSession = current ? nextSessions.find((session) => session.session_id === current) ?? null : null;
          if (liveSessionId && current === liveSessionId) return liveSessionId;
          if (liveSessionId && (!current || !currentSession || Number(currentSession.trade_count ?? 0) === 0)) {
            return liveSessionId;
          }
          if (current && currentSession) {
            return current;
          }
          return liveSessionId ?? nextSessions.find((session) => session.status === 'active')?.session_id ?? nextSessions[0]?.session_id ?? null;
        });
      } catch {
        // ignore transient session metadata failures
      }
    };
    void syncSessions();
    const interval = window.setInterval(syncSessions, 15000);
    return () => {
      mounted = false;
      window.clearInterval(interval);
    };
  }, []);

  useEffect(() => {
    const handler = (event: Event) => {
      const detail = (event as CustomEvent<Partial<PaperSessionSummary> & { session_id: string }>).detail;
      if (!detail?.session_id) return;
      setSessions((current) => current.map((session) => (
        session.session_id === detail.session_id ? { ...session, ...detail } : session
      )));
    };
    // PAPER_REALISM: NOTE_5 reflect comparator label edits here without reloading the page.
    window.addEventListener('session-label-updated', handler as EventListener);
    return () => window.removeEventListener('session-label-updated', handler as EventListener);
  }, []);

  useEffect(() => {
    if (!visible) return undefined;
    let mounted = true;
    let controller: AbortController | null = null;

    const fetchData = async (initial = false) => {
      controller?.abort();
      controller = new AbortController();
      if (initial) setLoading(true);
      try {
        const next = await api.getExecutionQuality({
          limit: 50,
          session_only: selectedSessionId ? undefined : true,
          session_id: selectedSessionId ?? undefined,
          signal: controller.signal,
        }) as ExecutionQualityResponse;
        if (!mounted) return;
        const nextHash = executionHash(next);
        if (nextHash !== previousHashRef.current) {
          previousHashRef.current = nextHash;
          setData(next);
        }
        hasSuccessfulFetchRef.current = true;
        setLastUpdatedAt(Date.now());
        setError(null);
      } catch (err) {
        if (!mounted) return;
        if ((err as Error).name === 'AbortError') return;
        // PAPER_REALISM: NOTE_7 keep the last good execution-quality snapshot visible during transient proxy/network blips.
        if (hasSuccessfulFetchRef.current) {
          setError(null);
          return;
        }
        setError('Execution quality temporarily unavailable. Retrying…');
      } finally {
        if (mounted && initial) setLoading(false);
      }
    };

    fetchData(true).catch(() => undefined);
    const interval = window.setInterval(() => {
      fetchData(false).catch(() => undefined);
    }, 5000);

    return () => {
      mounted = false;
      controller?.abort();
      window.clearInterval(interval);
    };
  }, [selectedSessionId, visible]);

  const chartData = useMemo(
    () => data.trades.map((trade, index) => ({
      index: data.trades.length - index,
      symbol: trade.symbol,
      side: String(trade.side ?? '').toUpperCase(),
      slippage_bps: num(trade.slippage_bps, 0),
      fill_quality: trade.fill_quality ?? 'mixed',
      net_pnl: num(trade.net_pnl, 0),
      opened_at: trade.opened_at,
    })),
    [data.trades],
  );

  const depthData = useMemo(() => {
    const breakdown = data.summary.depth_source_breakdown;
    return [
      { name: 'ws_realtime', label: 'WS', value: breakdown.ws_realtime, fill: DEPTH_COLORS.ws_realtime },
      { name: 'atr_synthetic_depth', label: 'ATR', value: breakdown.atr_synthetic_depth, fill: DEPTH_COLORS.atr_synthetic_depth },
      { name: 'heuristic_fallback', label: 'EST', value: breakdown.heuristic_fallback, fill: DEPTH_COLORS.heuristic_fallback },
    ].filter((item) => item.value > 0);
  }, [data.summary.depth_source_breakdown]);

  const summary = data.summary;
  const totalDepth = Math.max(1, depthData.reduce((sum, item) => sum + item.value, 0));
  const lastUpdatedLabel = lastUpdatedAt ? `Last updated: ${elapsedSeconds}s ago` : 'Waiting for first sync';
  const effectiveSessionId = paperStatusSessionId ?? selectedSessionId ?? data.session_id ?? null;
  const selectedSession = sessions.find((session) => session.session_id === effectiveSessionId);
  const selectedSessionText = selectedSession
    ? `${sessionOptionLabel(selectedSession)}${selectedSession.status === 'active' ? ' (live)' : ''}`
    : (effectiveSessionId ? `#${String(effectiveSessionId).replace(/^session_/, '')}` : 'Current session');

  return (
    <section ref={rootRef} className="space-y-4">
      <div className={`${cardClass} rounded-lg p-4`}>
        <div className="flex flex-col gap-2 md:flex-row md:items-center md:justify-between">
          <div>
            <div className="text-xs uppercase tracking-[0.14em] text-zinc-500">Execution Quality</div>
            <h2 className="mt-1 text-lg font-semibold text-zinc-100">Paper fill realism</h2>
            <div className="relative mt-2">
              <button
                type="button"
                onClick={() => setMenuOpen((open) => !open)}
                className="inline-flex items-center gap-2 rounded-md border border-zinc-800 bg-zinc-900/80 px-3 py-1.5 text-xs text-zinc-300 transition hover:border-amber-300/40 hover:text-zinc-100"
              >
                <span>{selectedSessionText}</span>
                <ChevronDown size={14} />
              </button>
              {menuOpen ? (
                <div className="absolute left-0 z-20 mt-2 w-[320px] rounded-lg border border-zinc-800 bg-zinc-950/95 p-2 shadow-2xl">
                  {sessions.map((session) => (
                    <button
                      key={session.session_id}
                      type="button"
                      onClick={() => {
                        setSelectedSessionId(session.session_id);
                        setMenuOpen(false);
                      }}
                      className="flex w-full items-start justify-between rounded-md px-3 py-2 text-left text-sm transition hover:bg-zinc-900"
                    >
                      <div className="min-w-0">
                        <div className="truncate font-mono text-zinc-100">
                          {sessionOptionLabel(session)}{session.status === 'active' ? ' (live)' : ''}
                        </div>
                        <div className="text-xs text-zinc-500">
                          {new Date(session.started_at * 1000).toLocaleDateString([], { day: '2-digit', month: 'short' })}, {session.trade_count} trades, {money(session.net_pnl)}
                        </div>
                      </div>
                    </button>
                  ))}
                </div>
              ) : null}
            </div>
          </div>
          <div className="text-xs text-zinc-500">
            {loading ? 'Syncing execution quality…' : lastUpdatedLabel}
          </div>
        </div>
        {error ? (
          <div className="mt-3 rounded-md border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
            {error}
          </div>
        ) : null}
      </div>

      <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-4">
        <StatCard
          label="Avg Slippage"
          value={`${summary.avg_slippage_bps.toFixed(1)} bps`}
          tone={slippageTone(summary.avg_slippage_bps)}
          icon={<Gauge size={16} />}
          sub={`${summary.total_trades} closed trades`}
        />
        <StatCard
          label="Partial Fill Rate"
          value={`${summary.partial_fill_rate.toFixed(1)}%`}
          tone={partialTone(summary.partial_fill_rate)}
          icon={<Activity size={16} />}
          sub={`${summary.avg_partial_fill_count.toFixed(2)} partials/trade`}
        />
        <StatCard
          label="Fill Quality"
          value={String(summary.avg_fill_quality)}
          tone="text-zinc-100"
          icon={<Target size={16} />}
          sub={depthStatus(summary)}
          dot={FILL_TONE[summary.avg_fill_quality] ?? 'bg-amber-400'}
        />
        <StatCard
          label="Net PnL after costs"
          value={money(summary.net_pnl_after_costs)}
          tone={summary.net_pnl_after_costs >= 0 ? 'text-emerald-300' : 'text-rose-300'}
          icon={<Crosshair size={16} />}
          sub={`Fees ${money(-summary.total_fees_paid)} · Funding ${money(-summary.total_funding_paid)}`}
        />
      </div>

      <div className="grid gap-3 xl:grid-cols-[1.35fr_0.65fr]">
        <div className={`${cardClass} rounded-lg p-4`}>
          <div className="mb-3 flex items-center justify-between">
            <h3 className="text-sm font-semibold text-zinc-200">Slippage per trade</h3>
            <span className="text-xs text-zinc-500">5bps / 15bps guard rails</span>
          </div>
          <div className="h-64">
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={chartData} margin={{ left: 8, right: 12, top: 4, bottom: 0 }}>
                <XAxis dataKey="index" stroke="#71717a" fontSize={11} />
                <YAxis stroke="#71717a" fontSize={11} width={48} />
                <Tooltip
                  content={<SlippageTooltip />}
                />
                <ReferenceLine y={5} stroke="#34d399" strokeDasharray="4 4" />
                <ReferenceLine y={15} stroke="#fb7185" strokeDasharray="4 4" />
                <Line type="monotone" dataKey="slippage_bps" stroke="#fbbf24" strokeWidth={2} dot={false} activeDot={{ r: 4 }} />
              </LineChart>
            </ResponsiveContainer>
          </div>
        </div>

        <div className={`${cardClass} rounded-lg p-4`}>
          <div className="mb-3 flex items-center justify-between">
            <h3 className="text-sm font-semibold text-zinc-200">Depth source breakdown</h3>
            <span className="text-xs text-zinc-500">{summary.total_trades} trades</span>
          </div>
          <div className="h-64">
            <ResponsiveContainer width="100%" height="100%">
              <PieChart>
                <Pie
                  data={depthData}
                  dataKey="value"
                  nameKey="label"
                  innerRadius={52}
                  outerRadius={82}
                  paddingAngle={3}
                >
                  {depthData.map((entry) => (
                    <Cell key={entry.name} fill={entry.fill} />
                  ))}
                </Pie>
                <Tooltip
                  contentStyle={{ background: '#09090b', border: '1px solid #27272a', color: '#e4e4e7' }}
                  formatter={(value: number, name: string) => {
                    const pctShare = totalDepth ? `${((num(value, 0) / totalDepth) * 100).toFixed(1)}%` : '0.0%';
                    return [`${value} trades · ${pctShare}`, name];
                  }}
                />
                <Legend />
              </PieChart>
            </ResponsiveContainer>
          </div>
          <div className="mt-2 text-sm text-zinc-300">{depthStatus(summary)}</div>
          <div className="mt-2 grid gap-2 text-xs text-zinc-500">
            {depthData.map((entry) => (
              <div key={entry.name} className="flex items-center justify-between">
                <span>{entry.label}</span>
                <span>{entry.value} · {((entry.value / totalDepth) * 100).toFixed(1)}%</span>
              </div>
            ))}
          </div>
        </div>
      </div>

      <div className={`${cardClass} rounded-lg p-4`}>
        <div className="mb-3 flex items-center justify-between">
          <h3 className="text-sm font-semibold text-zinc-200">Execution history</h3>
          <span className="text-xs text-zinc-500">Most recent first</span>
        </div>
        <div className="overflow-x-auto">
          <table className="min-w-full border-separate border-spacing-0 text-sm">
            <thead>
              <tr className="text-left text-xs uppercase tracking-[0.14em] text-zinc-500">
                <th className="border-b border-zinc-800 px-3 py-2">Symbol</th>
                <th className="border-b border-zinc-800 px-3 py-2">Side</th>
                <th className="border-b border-zinc-800 px-3 py-2">Slippage</th>
                <th className="border-b border-zinc-800 px-3 py-2">Fill Quality</th>
                <th className="border-b border-zinc-800 px-3 py-2">Depth Source</th>
                <th className="border-b border-zinc-800 px-3 py-2">Partials</th>
                <th className="border-b border-zinc-800 px-3 py-2">Net PnL</th>
                <th className="border-b border-zinc-800 px-3 py-2">Time</th>
              </tr>
            </thead>
            <tbody>
              {data.trades.map((trade) => {
                const side = String(trade.side ?? '').toLowerCase();
                return (
                  <tr key={trade.trade_id} className="text-zinc-200">
                    <td className="border-b border-zinc-900 px-3 py-2 font-mono">{trade.symbol}</td>
                    <td className={`border-b border-zinc-900 px-3 py-2 ${side.includes('sell') || side.includes('short') ? 'text-rose-300' : 'text-emerald-300'}`}>
                      {side.includes('sell') || side.includes('short') ? 'SELL' : 'BUY'}
                    </td>
                    <td className={`border-b border-zinc-900 px-3 py-2 font-mono ${slippageTone(num(trade.slippage_bps, 0))}`}>
                      {trade.slippage_bps == null ? '--' : `${num(trade.slippage_bps, 0).toFixed(2)} bps`}
                    </td>
                    <td className="border-b border-zinc-900 px-3 py-2">
                      <span className={`inline-flex rounded-full px-2 py-1 text-[11px] ${badgeClass(trade.fill_quality)}`}>
                        {trade.fill_quality ?? 'unknown'}
                      </span>
                    </td>
                    <td className="border-b border-zinc-900 px-3 py-2">
                      <span className={`inline-flex rounded-full px-2 py-1 text-[11px] ${depthBadgeClass(trade.depth_source)}`}>
                        {DEPTH_LABELS[trade.depth_source ?? ''] ?? 'EST'}
                      </span>
                    </td>
                    <td className="border-b border-zinc-900 px-3 py-2 font-mono">{num(trade.partial_fill_count, 0)}</td>
                    <td className={`border-b border-zinc-900 px-3 py-2 font-mono ${num(trade.net_pnl, 0) >= 0 ? 'text-emerald-300' : 'text-rose-300'}`}>
                      {money(trade.net_pnl, 3)}
                    </td>
                    <td className="border-b border-zinc-900 px-3 py-2 text-zinc-400">{shortTime(trade.closed_at ?? trade.opened_at)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        {data.trades.length === 0 ? (
          <div className="mt-4 rounded-lg border border-dashed border-zinc-800 px-4 py-10 text-center text-sm text-zinc-500">
            No execution-quality trades yet for this session.
          </div>
        ) : null}
      </div>
    </section>
  );
}

export default ExecutionQualityPanel;
