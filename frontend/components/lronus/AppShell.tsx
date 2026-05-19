'use client';

import dynamic from 'next/dynamic';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { AlertTriangle } from 'lucide-react';
import { Controls } from '@/components/lronus/Controls';
import { Dashboard } from '@/components/lronus/Dashboard';
import { OutcomeBoard } from '@/components/lronus/OutcomeBoard';
import type { AgentState, EquityPoint, ExecutionQualityResponse, KronosDecision, Metrics, Position, Trade } from '@/components/lronus/types';
import { netPnl, num, tradeKey } from '@/components/lronus/types';
import { useWebSocket } from '@/hooks/useWebSocket';
import { api } from '@/lib/api';

const WS_URL = process.env.NEXT_PUBLIC_WS_URL ?? 'ws://localhost:8000/ws/live';
const TRADE_HISTORY_LIMIT = 120;
const SNAPSHOT_TRADE_LIMIT = 120;
const SNAPSHOT_EQUITY_LIMIT = 240;
const EQUITY_HISTORY_LIMIT = 600;
const LIVE_SIM_CUTOFF_ID = 4119;
const SNAPSHOT_STORAGE_KEY = 'lronus-dashboard-snapshot-v2';
const VIEW_MODE_STORAGE_KEY = 'lronus-dashboard-view-mode-v1';
const POSITIONS_STALE_GRACE_MS = 45_000;
const ExecutionQualityPanel = dynamic(
  // PAPER_REALISM: FE_3 lazy-load the execution-quality panel to match existing code-splitting usage.
  () => import('@/components/lronus/ExecutionQualityPanel'),
  {
    ssr: false,
    loading: () => (
      <div className="rounded-lg border border-zinc-800 bg-zinc-950/80 px-4 py-10 text-sm text-zinc-500">
        Loading execution quality…
      </div>
    ),
  },
);
const SessionComparatorPanel = dynamic(
  // PAPER_REALISM: CMP_4 lazy-load the session comparator with the same dashboard integration pattern.
  () => import('@/components/lronus/SessionComparatorPanel'),
  {
    ssr: false,
    loading: () => (
      <div className="rounded-lg border border-zinc-800 bg-zinc-950/80 px-4 py-10 text-sm text-zinc-500">
        Loading session comparison…
      </div>
    ),
  },
);
const EMPTY_METRICS: Metrics = {
  total_pnl: 0,
  net_pnl: 0,
  gross_pnl: 0,
  fees: 0,
  win_rate: 0,
  profit_factor: 0,
  open_trades: 0,
  closed_trades: 0,
  wins: 0,
  losses: 0,
};

type ViewMode = 'all' | 'live';

function asArray<T>(value: unknown, keys: string[] = []): T[] {
  if (Array.isArray(value)) return value as T[];
  if (value && typeof value === 'object') {
    for (const key of keys) {
      const inner = (value as Record<string, unknown>)[key];
      if (Array.isArray(inner)) return inner as T[];
    }
  }
  return [];
}

function mergeTrade(list: Trade[], next: Trade): Trade[] {
  const key = tradeKey(next);
  const orderKey = next.order_id ?? next.entry_order_id;
  const existing = list.findIndex((trade) => (
    tradeKey(trade) === key
    || (orderKey != null && (trade.order_id === orderKey || trade.entry_order_id === orderKey))
  ));
  if (existing === -1) return [next, ...list].slice(0, TRADE_HISTORY_LIMIT);
  return list.map((trade, index) => (index === existing ? { ...trade, ...next } : trade));
}

function isClosedTrade(trade: Trade): boolean {
  return String(trade.status ?? '').toLowerCase() === 'closed'
    || ['win', 'loss', 'invalid'].includes(String(trade.outcome ?? '').toLowerCase())
    || Boolean(trade.exit_reason || trade.closed_at);
}

function mergePosition(list: Position[], next: Position): Position[] {
  const id = String(next.position_id ?? next.id ?? next.symbol);
  const isClosed = String((next as Position & { status?: string }).status ?? '').toLowerCase() === 'closed' || Number(next.size ?? next.vol ?? 1) === 0;
  if (isClosed) return list.filter((position) => String(position.position_id ?? position.id ?? position.symbol) !== id);
  const existing = list.findIndex((position) => String(position.position_id ?? position.id ?? position.symbol) === id);
  if (existing === -1) return [next, ...list];
  return list.map((position, index) => (index === existing ? { ...position, ...next } : position));
}

function positionKey(position: Position): string {
  return String(position.position_id ?? position.id ?? `${position.symbol}-${position.side ?? position.action ?? ''}`);
}

function positionKeyFromTrade(trade: Trade): string {
  return String(trade.order_id ?? trade.entry_order_id ?? trade.id ?? trade.trade_id ?? `${trade.symbol}-${trade.side ?? trade.action ?? ''}`);
}

function mergeTradeSnapshot(current: Trade[], next: Trade[]): Trade[] {
  if (next.length === 0) return current;
  const byKey = new Map<string, Trade>();
  next.forEach((trade) => {
    const key = tradeKey(trade);
    byKey.set(key, { ...(byKey.get(key) ?? {}), ...trade });
  });
  current
    .filter((trade) => !isClosedTrade(trade))
    .forEach((trade) => {
      const key = tradeKey(trade);
      if (!byKey.has(key)) byKey.set(key, trade);
    });
  return Array.from(byKey.values()).slice(0, TRADE_HISTORY_LIMIT);
}

function mergePositionSnapshot(current: Position[], next: Position[], tradesSnapshot: Trade[]): Position[] {
  const currentByKey = new Map(current.map((position) => [positionKey(position), position]));
  return next.map((position) => ({
    ...(currentByKey.get(positionKey(position)) ?? {}),
    ...position,
  }));
}

function openTradesFrom(trades: Trade[]): Trade[] {
  return trades.filter((trade) => String(trade.status ?? '').toLowerCase() === 'open');
}

function normalizeDecision(data: Record<string, unknown>): KronosDecision {
  return {
    id: String(data.id ?? data.ts ?? `${data.symbol ?? 'unknown'}-${Date.now()}`),
    ts: (data.ts ?? data.timestamp ?? Date.now()) as string | number,
    symbol: String(data.symbol ?? 'UNKNOWN'),
    direction: String(data.direction ?? data.side ?? data.action ?? '--'),
    confidence: data.confidence as number | string | null,
    rr: (data.rr ?? data.rr_at_entry ?? data.predicted_rr) as number | string | null,
    horizon: (data.horizon ?? data.forecast_horizon ?? '--') as string | number,
    generated_trade: Boolean(data.generated_trade ?? data.trade_created ?? data.executed),
    filtered: Boolean(data.filtered ?? data.vetoed ?? data.blocked),
    filter_reason: (data.filter_reason ?? data.veto_reason ?? data.block_reason) as string | null,
    reason: (data.reason ?? data.message) as string | null,
  };
}

function tradeIdNumber(trade: Trade): number {
  return num(trade.id ?? trade.trade_id, 0);
}

function tradeTimestamp(trade: Trade): number {
  const raw = trade.closed_at ?? trade.created_at ?? trade.timestamp ?? 0;
  if (typeof raw === 'number') {
    return raw > 10_000_000_000 ? raw / 1000 : raw;
  }
  const parsed = new Date(String(raw)).getTime();
  return Number.isFinite(parsed) ? parsed / 1000 : 0;
}

function countPendingEntries(trades: Trade[], positions: Position[]): number {
  const positionKeys = new Set(positions.map(positionKey));
  const positionSymbols = new Set(positions.map((position) => position.symbol));
  return trades.filter((trade) => {
    if (String(trade.status ?? '').toLowerCase() !== 'open') return false;
    const tradeKey = positionKeyFromTrade(trade);
    return !positionKeys.has(tradeKey) && !positionSymbols.has(trade.symbol);
  }).length;
}

function deriveMetrics(trades: Trade[], positions: Position[]): Metrics {
  const closed = trades.filter((trade) => String(trade.status ?? 'closed').toLowerCase() !== 'open');
  const wins = closed.filter((trade) => String(trade.outcome ?? '').toLowerCase() === 'win' || netPnl(trade) > 0).length;
  const losses = closed.filter((trade) => String(trade.outcome ?? '').toLowerCase() === 'loss' || netPnl(trade) < 0).length;
  const net = closed.reduce((sum, trade) => sum + netPnl(trade), 0);
  const gross = closed.reduce((sum, trade) => sum + num(trade.gross_pnl, netPnl(trade)), 0);
  const fees = closed.reduce((sum, trade) => sum + Math.abs(num(trade.fees)), 0);
  const grossWins = closed.filter((trade) => netPnl(trade) > 0).reduce((sum, trade) => sum + netPnl(trade), 0);
  const grossLosses = Math.abs(closed.filter((trade) => netPnl(trade) < 0).reduce((sum, trade) => sum + netPnl(trade), 0));

  return {
    total_pnl: net,
    net_pnl: net,
    gross_pnl: gross,
    fees,
    wins,
    losses,
    win_rate: closed.length ? wins / closed.length : 0,
    profit_factor: grossLosses > 0 ? grossWins / grossLosses : 0,
    open_trades: positions.length,
    closed_trades: closed.length,
  };
}

export default function AppShell() {
  const { status: wsStatus, lastMessage } = useWebSocket(WS_URL);
  const [loading, setLoading] = useState(true);
  const [hydrated, setHydrated] = useState(false);
  const [lastSyncAt, setLastSyncAt] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [agentState, setAgentState] = useState<AgentState>('unknown');
  const [viewMode, setViewMode] = useState<ViewMode>('all');
  const [metrics, setMetrics] = useState<Metrics>(EMPTY_METRICS);
  const [trades, setTrades] = useState<Trade[]>([]);
  const [positions, setPositions] = useState<Position[]>([]);
  const [lastNonEmptyPositionsAt, setLastNonEmptyPositionsAt] = useState<number | null>(null);
  const [equity, setEquity] = useState<EquityPoint[]>([]);
  const [decisions, setDecisions] = useState<KronosDecision[]>([]);
  const [executionQuality, setExecutionQuality] = useState<ExecutionQualityResponse | null>(null);
  const tradesRef = useRef<Trade[]>([]);
  const lastNonEmptyPositionsAtRef = useRef<number | null>(null);

  useEffect(() => {
    tradesRef.current = trades;
  }, [trades]);

  useEffect(() => {
    lastNonEmptyPositionsAtRef.current = lastNonEmptyPositionsAt;
  }, [lastNonEmptyPositionsAt]);

  const updateViewMode = useCallback((next: ViewMode) => {
    setViewMode(next);
    if (typeof window !== 'undefined') {
      try {
        window.localStorage.setItem(VIEW_MODE_STORAGE_KEY, next);
      } catch {
        // ignore storage errors
      }
    }
  }, []);

  const loadSnapshot = useCallback(async (showLoading = false) => {
    if (showLoading) setLoading(true);
    setError(null);
    try {
      let latestTradesSnapshot: Trade[] = [];
      await Promise.allSettled([
        api.getMetrics()
          .then((metricsValue) => setMetrics((metricsValue ?? EMPTY_METRICS) as Metrics)),
        api.getExecutionQuality({
          limit: 50,
          // PAPER_REALISM: SESSION_2 keep top-level execution metrics aligned with the active scope.
          session_only: viewMode === 'live',
        }).then((value) => setExecutionQuality((value ?? null) as ExecutionQualityResponse)),
        api.getTrades(TRADE_HISTORY_LIMIT, undefined, true)
          .then((tradesValue) => {
            latestTradesSnapshot = asArray<Trade>(tradesValue, ['trades', 'items', 'data']);
            setTrades((current) => mergeTradeSnapshot(current, latestTradesSnapshot));
          }),
        api.getPositions()
          .then((positionsValue) => {
            const nextPositions = asArray<Position>(positionsValue, ['positions', 'items', 'data']);
            setPositions((current) => {
              const fallbackTrades = latestTradesSnapshot.length > 0 ? latestTradesSnapshot : tradesRef.current;
              const hasOpenTrades = openTradesFrom(fallbackTrades).length > 0;
              const withinGrace = Boolean(
                current.length > 0
                && hasOpenTrades
                && lastNonEmptyPositionsAtRef.current
                && Date.now() - lastNonEmptyPositionsAtRef.current < POSITIONS_STALE_GRACE_MS,
              );

              if (nextPositions.length === 0 && withinGrace) {
                return current;
              }

              const merged = mergePositionSnapshot(current, nextPositions, fallbackTrades);
              if (merged.length > 0) {
                setLastNonEmptyPositionsAt(Date.now());
              }
              return merged;
            });
          }),
        api.getEquity(EQUITY_HISTORY_LIMIT)
          .then((equityValue) => {
            const nextEquity = asArray<EquityPoint>(equityValue, ['curve', 'equity', 'points', 'data']);
            if (nextEquity.length > 0) {
              setEquity(nextEquity);
            }
          }),
      ]);
      setLastSyncAt(Date.now());
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      if (showLoading) setLoading(false);
    }
  }, [viewMode]);

  useEffect(() => {
    setHydrated(true);
    try {
      const storedViewMode = window.localStorage.getItem(VIEW_MODE_STORAGE_KEY);
      if (storedViewMode === 'live' || storedViewMode === 'all') {
        setViewMode(storedViewMode);
      }
      const raw = window.localStorage.getItem(SNAPSHOT_STORAGE_KEY);
      if (raw) {
        const snapshot = JSON.parse(raw) as {
          metrics?: Metrics;
          trades?: Trade[];
          positions?: Position[];
          equity?: EquityPoint[];
          executionQuality?: ExecutionQualityResponse | null;
          agentState?: AgentState;
          lastSyncAt?: number;
        };
        if (snapshot.metrics) setMetrics(snapshot.metrics);
        if (Array.isArray(snapshot.trades)) setTrades(snapshot.trades);
        if (Array.isArray(snapshot.positions)) {
          setPositions(snapshot.positions);
          if (snapshot.positions.length > 0) {
            setLastNonEmptyPositionsAt(snapshot.lastSyncAt ?? Date.now());
          }
        }
        if (Array.isArray(snapshot.equity)) setEquity(snapshot.equity);
        if (snapshot.executionQuality) setExecutionQuality(snapshot.executionQuality);
        if (snapshot.agentState) setAgentState(snapshot.agentState);
        if (snapshot.lastSyncAt) setLastSyncAt(snapshot.lastSyncAt);
      }
    } catch {
      // ignore bad cached snapshot
    }
  }, []);

  useEffect(() => {
    if (!hydrated) return;
    try {
      window.localStorage.setItem(VIEW_MODE_STORAGE_KEY, viewMode);
      window.localStorage.setItem(
        SNAPSHOT_STORAGE_KEY,
        JSON.stringify({
          metrics,
          trades: trades.slice(0, SNAPSHOT_TRADE_LIMIT),
          positions,
          equity: equity.slice(-SNAPSHOT_EQUITY_LIMIT),
          executionQuality,
          agentState,
          lastSyncAt,
        }),
      );
    } catch {
      // ignore storage errors
    }
  }, [hydrated, metrics, trades, positions, equity, executionQuality, agentState, lastSyncAt, viewMode]);

  useEffect(() => {
    let cancelled = false;

    loadSnapshot(true).finally(() => {
      if (!cancelled) setLoading(false);
    });
    api.getState()
      .then((value) => {
        if (cancelled || !value || typeof value !== 'object') return;
        const state = String((value as Record<string, unknown>).agent_running ?? (value as Record<string, unknown>).running ?? '').toLowerCase();
        setAgentState(state === 'true' || state === 'running' ? 'running' : state === 'false' || state === 'stopped' ? 'stopped' : 'unknown');
      })
      .catch(() => undefined);

    const interval = window.setInterval(() => {
      loadSnapshot(false).catch(() => undefined);
    }, 10_000);

    return () => {
      cancelled = true;
      window.clearInterval(interval);
    };
  }, [loadSnapshot]);

  useEffect(() => {
    if (!lastMessage) return;
    const payload = lastMessage.data as Record<string, unknown>;

    switch (lastMessage.type) {
      case 'trade_update':
      case 'trade':
      case 'trade_closed':
        setTrades((current) => mergeTrade(current, payload as Trade));
        break;
      case 'position_update':
        setPositions((current) => {
          const merged = mergePosition(current, payload as Position);
          if (merged.length > 0) setLastNonEmptyPositionsAt(Date.now());
          return merged;
        });
        break;
      case 'positions':
        setPositions((current) => {
          const nextPositions = asArray<Position>(payload, ['positions', 'data']);
          const hasOpenTrades = openTradesFrom(trades).length > 0;
          const withinGrace = Boolean(
            current.length > 0
            && hasOpenTrades
            && lastNonEmptyPositionsAt
            && Date.now() - lastNonEmptyPositionsAt < POSITIONS_STALE_GRACE_MS,
          );
          if (nextPositions.length === 0 && withinGrace) return current;
          if (nextPositions.length > 0) setLastNonEmptyPositionsAt(Date.now());
          return nextPositions;
        });
        break;
      case 'agent_status':
      case 'agent_control': {
        const state = String(payload.status ?? payload.state ?? payload.agent_running ?? payload.running ?? '').toLowerCase();
        if (state === 'running' || state === 'true') setAgentState('running');
        if (state === 'stopped' || state === 'false') setAgentState('stopped');
        break;
      }
      case 'kronos_decision':
      case 'decision':
      case 'strategy_decision':
      case 'kronos_forecast':
        setDecisions((current) => [normalizeDecision(payload), ...current].slice(0, 100));
        break;
      case 'init':
        if (Array.isArray(payload.trades)) setTrades(payload.trades as Trade[]);
        if (Array.isArray(payload.positions)) {
          const nextPositions = payload.positions as Position[];
          setPositions((current) => {
            if (nextPositions.length === 0 && current.length > 0) return current;
            if (nextPositions.length > 0) setLastNonEmptyPositionsAt(Date.now());
            return nextPositions;
          });
        }
        if (Array.isArray(payload.decisions)) setDecisions((payload.decisions as Record<string, unknown>[]).map(normalizeDecision));
        break;
      case 'error':
        setError(String(payload.message ?? payload.error ?? 'WebSocket error'));
        break;
      default:
        break;
    }
  }, [lastMessage]);

  const visibleTrades = useMemo(
    () => [...trades].sort((a, b) => {
      const left = new Date(String(a.closed_at ?? a.created_at ?? a.timestamp ?? 0)).getTime();
      const right = new Date(String(b.closed_at ?? b.created_at ?? b.timestamp ?? 0)).getTime();
      return (Number.isNaN(right) ? 0 : right) - (Number.isNaN(left) ? 0 : left);
    }),
    [trades],
  );
  const liveTrades = useMemo(
    () => visibleTrades.filter((trade) => tradeIdNumber(trade) > LIVE_SIM_CUTOFF_ID),
    [visibleTrades],
  );
  const liveTradeKeys = useMemo(
    () => new Set(liveTrades.filter((trade) => String(trade.status ?? '').toLowerCase() === 'open').map(positionKeyFromTrade)),
    [liveTrades],
  );
  const liveSymbols = useMemo(
    () => new Set(liveTrades.filter((trade) => String(trade.status ?? '').toLowerCase() === 'open').map((trade) => trade.symbol)),
    [liveTrades],
  );
  const allPositions = useMemo(() => positions, [positions]);
  const livePositions = useMemo(() => {
    const filtered = allPositions.filter((position) => (
      liveTradeKeys.has(positionKey(position)) || liveSymbols.has(position.symbol)
    ));
    return filtered;
  }, [allPositions, liveTradeKeys, liveSymbols]);
  const pendingEntryCountAll = useMemo(
    () => countPendingEntries(visibleTrades, allPositions),
    [visibleTrades, allPositions],
  );
  const pendingEntryCountLive = useMemo(
    () => countPendingEntries(liveTrades, livePositions),
    [liveTrades, livePositions],
  );
  const liveCutoffTimestamp = useMemo(() => {
    if (liveTrades.length === 0) return 0;
    return Math.min(...liveTrades.map(tradeTimestamp).filter((ts) => ts > 0));
  }, [liveTrades]);
  const liveEquity = useMemo(() => {
    const closed = [...liveTrades]
      .filter((trade) => String(trade.status ?? 'closed').toLowerCase() !== 'open')
      .sort((a, b) => tradeTimestamp(a) - tradeTimestamp(b));
    let cumulative = 0;
    return closed.map((trade, index) => {
      cumulative += netPnl(trade);
      return {
        index,
        timestamp: tradeTimestamp(trade),
        cumulative_pnl: cumulative,
        pnl: cumulative,
        equity: cumulative,
      };
    });
  }, [liveTrades]);

  const activeTrades = viewMode === 'live' ? liveTrades : visibleTrades;
  const activePositions = viewMode === 'live' ? livePositions : allPositions;
  const activeEquity = viewMode === 'live' ? liveEquity : equity;
  const activeMetrics = viewMode === 'live' ? deriveMetrics(activeTrades, activePositions) : metrics;
  const pendingEntryCount = viewMode === 'live' ? pendingEntryCountLive : pendingEntryCountAll;
  const syncLabel = lastSyncAt
    ? `Last sync ${new Date(lastSyncAt).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })}`
    : 'Waiting for first sync';

  return (
    <main className="min-h-screen bg-[#0a0a0f] text-zinc-100">
      <div className="mx-auto max-w-[1760px] space-y-4 px-4 py-4 xl:px-6">
        <Controls agentState={agentState} wsStatus={wsStatus} onStateChange={setAgentState} />

        {error && (
          <div className="flex items-center gap-2 rounded-lg border border-amber-400/30 bg-amber-400/10 px-3 py-2 text-sm text-amber-100">
            <AlertTriangle size={16} />
            {error}
          </div>
        )}

        <div className="flex flex-col gap-3 rounded-lg border border-zinc-800 bg-zinc-950/80 px-4 py-3 md:flex-row md:items-center md:justify-between">
          <div>
            <div className="text-xs uppercase tracking-[0.14em] text-zinc-500">Analytics scope</div>
            <div className="mt-1 text-sm text-zinc-200">
              {viewMode === 'all'
                ? 'Showing full agent history.'
                : `Showing live-sim test only (trade id > ${LIVE_SIM_CUTOFF_ID}${liveCutoffTimestamp ? `, from ${new Date(liveCutoffTimestamp * 1000).toLocaleString()}` : ''}).`}
            </div>
            <div className="mt-1 text-xs text-zinc-500">
              {loading ? 'Syncing data…' : syncLabel}
            </div>
          </div>
          <div className="inline-flex w-full rounded-lg border border-zinc-800 bg-zinc-900 p-1 md:w-auto">
            <button
              type="button"
              onClick={() => updateViewMode('all')}
              className={`flex-1 rounded-md px-3 py-2 text-sm transition md:flex-none ${viewMode === 'all' ? 'bg-amber-400 text-zinc-950' : 'text-zinc-300 hover:bg-zinc-800'}`}
            >
              Desde Sempre
            </button>
            <button
              type="button"
              onClick={() => updateViewMode('live')}
              className={`flex-1 rounded-md px-3 py-2 text-sm transition md:flex-none ${viewMode === 'live' ? 'bg-amber-400 text-zinc-950' : 'text-zinc-300 hover:bg-zinc-800'}`}
            >
              Test Live
            </button>
          </div>
        </div>

        <Dashboard
          metrics={activeMetrics}
          trades={activeTrades}
          positions={activePositions}
          equity={activeEquity}
          pendingEntries={pendingEntryCount}
          loading={loading}
          executionQuality={executionQuality}
        />

        <OutcomeBoard positions={activePositions} trades={activeTrades} pendingEntries={pendingEntryCount} />

        <ExecutionQualityPanel />
        <SessionComparatorPanel />
      </div>
    </main>
  );
}
