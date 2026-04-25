'use client';

import React, { useEffect, useState, useCallback, useRef } from 'react';
import Header from '@/components/Header';
import PerformanceDashboard from '@/components/PerformanceDashboard';
import LiveTradeFeed, { Trade } from '@/components/LiveTradeFeed';
import OpenPositions, { Position } from '@/components/OpenPositions';
import AgentStatus from '@/components/AgentStatus';
import MarketDataPanel from '@/components/MarketDataPanel';
import DecisionPanel from '@/components/DecisionPanel';
import AgentChat from '@/components/AgentChat';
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
  const [symbols,      setSymbols]      = useState<string[]>(['BTC_USDT']);
  const [selectedSymbol, setSelectedSymbol] = useState('BTC_USDT');
  const [symbolStates, setSymbolStates] = useState<Record<string, any>>({});
  const [markets,      setMarkets]      = useState<Record<string, any>>({});
  const [signals,      setSignals]      = useState<Record<string, any>>({});
  const [decisions,    setDecisions]    = useState<Record<string, any>>({});
  const [risks,        setRisks]        = useState<Record<string, any>>({});
  const [paper,        setPaper]        = useState(true);
  const [cycleCount,   setCycleCount]   = useState(0);
  const [priceHistory, setPriceHistory] = useState<Record<string, { timestamp: number; price: number }[]>>({});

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
        if (data.symbols?.length) {
          setSymbols(data.symbols);
          setSelectedSymbol((current) => data.symbols.includes(current) ? current : data.symbols[0]);
        }
        if (data.symbol_states) setSymbolStates(data.symbol_states);
        if (data.paper_trading != null) setPaper(data.paper_trading);
        setCycleCount(data.cycle_count ?? 0);
        break;

      case 'positions':
        setPositions((current) => {
          const other = current.filter((p) => p.symbol !== data.symbol);
          return [...other, ...(data.positions ?? [])];
        });
        if (data.balance) setBalance(data.balance);
        break;

      case 'market_data':
        setMarket(data);
        setMarkets((current) => ({ ...current, [data.symbol]: data }));
        setPriceHistory((h) => {
          const history = h[data.symbol] ?? [];
          const next = [...history, { timestamp: lastMessage.ts, price: data.price }];
          return { ...h, [data.symbol]: next.slice(-MAX_PRICE_HISTORY) };
        });
        break;

      case 'signal':
        setSignal(data);
        setSignals((current) => ({ ...current, [data.symbol]: data }));
        break;

      case 'decision':
        setDecision(data);
        setDecisions((current) => ({ ...current, [data.symbol]: data }));
        break;

      case 'risk':
        setRisk(data);
        setRisks((current) => ({ ...current, [data.symbol]: data }));
        break;

      case 'trade':
        setTrades((t) => [data as Trade, ...t].slice(0, 50));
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
        if (agentsRes.value.orchestrator?.symbols?.length) {
          const nextSymbols = agentsRes.value.orchestrator.symbols;
          setSymbols(nextSymbols);
          setSelectedSymbol((current) => nextSymbols.includes(current) ? current : nextSymbols[0]);
        }
        if (agentsRes.value.orchestrator?.symbol_states) {
          setSymbolStates(agentsRes.value.orchestrator.symbol_states);
        }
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
  const activeMarket = markets[selectedSymbol] ?? symbolStates[selectedSymbol]?.market ?? market;
  const activeSignal = signals[selectedSymbol] ?? symbolStates[selectedSymbol]?.signal ?? signal;
  const activeDecision = decisions[selectedSymbol] ?? symbolStates[selectedSymbol]?.decision ?? decision;
  const activeRisk = risks[selectedSymbol] ?? risk;
  const activePriceHistory = priceHistory[selectedSymbol] ?? [];

  return (
    <div className="min-h-screen" style={{ background: 'var(--bg-primary)' }}>
      <Header
        connected={connected}
        paperTrading={paper}
        symbol={symbols.length > 1 ? `${symbols.length} markets` : symbol}
        cycleCount={cycleCount}
        onCycleRun={fetchAll}
      />

      <main className="max-w-[1600px] mx-auto p-3 sm:p-4 space-y-4">
        <div className="flex flex-wrap gap-2">
          {symbols.map((item) => {
            const state = symbolStates[item];
            const isSelected = item === selectedSymbol;
            return (
              <button
                key={item}
                onClick={() => setSelectedSymbol(item)}
                className={`text-xs px-3 py-1.5 rounded font-mono transition-all ${
                  isSelected ? 'badge-green' : 'badge-blue'
                }`}
              >
                {item}
                {state?.status && (
                  <span className="ml-2 opacity-75 font-sans">{state.status}</span>
                )}
              </button>
            );
          })}
        </div>

        {/* Row 1: Performance + Market + Decision */}
        <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
          <div className="lg:col-span-2">
            <PerformanceDashboard metrics={metrics} balance={balance} />
          </div>
          <div className="space-y-4">
            <MarketDataPanel
              market={activeMarket}
              signal={activeSignal}
              priceHistory={activePriceHistory}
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
            <DecisionPanel decision={activeDecision} risk={activeRisk} />
          </div>
          <div>
            <AgentStatus agents={agents} orchestrator={orchestrator} />
          </div>
        </div>

        <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
          <div className="lg:col-span-2">
            <AgentChat symbol={selectedSymbol} />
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
