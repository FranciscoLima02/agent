'use client';

import React, { useEffect, useState, useCallback, useRef } from 'react';
import Header from '@/components/Header';
import PerformanceDashboard from '@/components/PerformanceDashboard';
import LiveTradeFeed, { Trade } from '@/components/LiveTradeFeed';
import OpenPositions, { Position } from '@/components/OpenPositions';
import AgentStatus from '@/components/AgentStatus';
import MarketDataPanel from '@/components/MarketDataPanel';
import DecisionPanel from '@/components/DecisionPanel';
import { useWebSocket } from '@/hooks/useWebSocket';
import { api } from '@/lib/api';

const WS_URL = process.env.NEXT_PUBLIC_WS_URL ?? 'ws://localhost:8000/ws/live';

const MAX_PRICE_HISTORY = 60;

export default function DashboardPage() {
  /* ── State ─────────────────────────────────────────────────────────────── */
  const [trades,       setTrades]       = useState<Trade[]>([]);
  const [positions,    setPositions]    = useState<Position[]>([]);
  const [metrics,      setMetrics]      = useState<any>(null);
  const [balance,      setBalance]      = useState<any>(null);
  const [agents,       setAgents]       = useState<Record<string, any>>({});
  const [orchestrator, setOrchestrator] = useState<any>(null);
  const [market,       setMarket]       = useState<any>(null);
  const [signal,       setSignal]       = useState<any>(null);
  const [decision,     setDecision]     = useState<any>(null);
  const [risk,         setRisk]         = useState<any>(null);
  const [symbol,       setSymbol]       = useState('BTC_USDT');
  const [paper,        setPaper]        = useState(true);
  const [cycleCount,   setCycleCount]   = useState(0);
  const [priceHistory, setPriceHistory] = useState<{ timestamp: number; price: number }[]>([]);

  const initialLoadDone = useRef(false);

  /* ── WebSocket ─────────────────────────────────────────────────────────── */
  const { connected, lastMessage } = useWebSocket(WS_URL);

  useEffect(() => {
    if (!lastMessage) return;
    const { type, data } = lastMessage;

    switch (type) {
      case 'init':
        if (data.metrics)      setMetrics({ ...data.metrics, equity_curve: data.equity_curve ?? [] });
        if (data.positions)    setPositions(data.positions ?? []);
        if (data.balance)      setBalance(data.balance);
        if (data.agents)       setAgents(data.agents);
        if (data.orchestrator) setOrchestrator(data.orchestrator);
        if (data.recent_trades) setTrades(data.recent_trades.slice(-50));
        if (data.symbol)       setSymbol(data.symbol);
        if (data.paper_trading != null) setPaper(data.paper_trading);
        setCycleCount(data.cycle_count ?? 0);
        break;

      case 'positions':
        setPositions(data.positions ?? []);
        if (data.balance) setBalance(data.balance);
        break;

      case 'market_data':
        setMarket(data);
        setPriceHistory((h) => {
          const next = [...h, { timestamp: lastMessage.ts, price: data.price }];
          return next.slice(-MAX_PRICE_HISTORY);
        });
        break;

      case 'signal':
        setSignal(data);
        break;

      case 'decision':
        setDecision(data);
        break;

      case 'risk':
        setRisk(data);
        break;

      case 'trade':
        setTrades((t) => [...t.slice(-49), data as Trade]);
        break;

      case 'cycle_start':
        setCycleCount(data.cycle ?? 0);
        break;

      case 'error':
        console.warn('WS error event:', data.message);
        break;
    }
  }, [lastMessage]);

  /* ── Initial REST fetch ────────────────────────────────────────────────── */
  const fetchAll = useCallback(async () => {
    try {
      const [metricsRes, equityRes, tradesRes, agentsRes] = await Promise.allSettled([
        api.getMetrics(),
        api.getEquity(),
        api.getTrades(50),
        api.getAgents(),
      ]);

      if (metricsRes.status === 'fulfilled') {
        const curve = equityRes.status === 'fulfilled' ? (equityRes.value.curve ?? []) : [];
        setMetrics({ ...metricsRes.value, equity_curve: curve });
      }
      if (tradesRes.status === 'fulfilled') {
        setTrades(tradesRes.value.trades ?? []);
      }
      if (agentsRes.status === 'fulfilled') {
        setAgents(agentsRes.value.agents ?? {});
        setOrchestrator(agentsRes.value.orchestrator ?? null);
        setCycleCount(agentsRes.value.orchestrator?.cycle_count ?? 0);
      }
    } catch { /* ignore */ }
  }, []);

  useEffect(() => {
    if (!initialLoadDone.current) {
      initialLoadDone.current = true;
      fetchAll();
    }
  }, [fetchAll]);

  /* ── Periodic refresh (fallback) ───────────────────────────────────────── */
  useEffect(() => {
    const id = setInterval(fetchAll, 30_000);
    return () => clearInterval(id);
  }, [fetchAll]);

  /* ── Render ────────────────────────────────────────────────────────────── */
  return (
    <div className="min-h-screen" style={{ background: 'var(--bg-primary)' }}>
      <Header
        connected={connected}
        paperTrading={paper}
        symbol={symbol}
        cycleCount={cycleCount}
        onCycleRun={fetchAll}
      />

      <main className="max-w-[1600px] mx-auto p-3 sm:p-4 space-y-4">

        {/* Row 1: Performance + Market + Decision */}
        <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
          <div className="lg:col-span-2">
            <PerformanceDashboard metrics={metrics} balance={balance} />
          </div>
          <div className="space-y-4">
            <MarketDataPanel
              market={market}
              signal={signal}
              priceHistory={priceHistory}
              connected={connected}
            />
          </div>
        </div>

        {/* Row 2: Trade Feed + Positions + Decision */}
        <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
          <div className="lg:col-span-1">
            <LiveTradeFeed trades={trades} />
          </div>
          <div className="space-y-4">
            <OpenPositions positions={positions} />
            <DecisionPanel decision={decision} risk={risk} />
          </div>
          <div>
            <AgentStatus agents={agents} orchestrator={orchestrator} />
          </div>
        </div>

      </main>

      {/* Footer */}
      <footer className="text-center py-4 text-[10px] text-[var(--text-muted)] border-t mt-4"
              style={{ borderColor: 'var(--border)' }}>
        ⚠ Trading with leverage involves substantial risk of loss. Use at your own risk.
        {paper && ' | PAPER TRADING MODE — No real funds at risk.'}
      </footer>
    </div>
  );
}
