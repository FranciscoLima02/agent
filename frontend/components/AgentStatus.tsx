'use client';

import React from 'react';
import { Bot, CheckCircle2, XCircle, Loader2, Clock, Brain } from 'lucide-react';

interface AgentInfo {
  name: string;
  status: string;
  [key: string]: any;
}

interface OrchestratorInfo {
  running: boolean;
  cycle_count: number;
  last_cycle_time: number | null;
  last_error: string | null;
}

interface Props {
  agents: Record<string, AgentInfo>;
  orchestrator: OrchestratorInfo | null;
}

function StatusIcon({ status }: { status: string }) {
  if (status === 'ok')      return <CheckCircle2 size={12} className="text-emerald-400" />;
  if (status === 'error')   return <XCircle size={12} className="text-red-400" />;
  if (status === 'running') return <Loader2 size={12} className="text-yellow-400 animate-spin" />;
  if (status === 'training')return <Brain size={12} className="text-purple-400 animate-pulse" />;
  return <Clock size={12} className="text-gray-500" />;
}

function StatusBadge({ status }: { status: string }) {
  const cls =
    status === 'ok'       ? 'badge-green' :
    status === 'error'    ? 'badge-red' :
    status === 'running'  ? 'badge-yellow' :
    status === 'training' ? 'badge-purple' :
    'badge-blue';

  return (
    <span className={`${cls} text-[10px] px-2 py-0.5 rounded-full uppercase`}>
      {status}
    </span>
  );
}

function AgentCard({ agent }: { agent: AgentInfo }) {
  const extras = Object.entries(agent)
    .filter(([k]) => !['name', 'status'].includes(k))
    .slice(0, 4);

  return (
    <div className="rounded-lg p-3" style={{ background: 'var(--bg-secondary)', border: '1px solid var(--border)' }}>
      <div className="flex items-center justify-between mb-2">
        <div className="flex items-center gap-1.5">
          <StatusIcon status={agent.status} />
          <span className="text-xs font-semibold text-[var(--text-primary)]">
            {agent.name?.replace('Agent', '')}
          </span>
        </div>
        <StatusBadge status={agent.status} />
      </div>
      <div className="space-y-0.5">
        {extras.map(([k, v]) => (
          <div key={k} className="flex justify-between text-[10px]">
            <span className="text-[var(--text-muted)] capitalize">{k.replace(/_/g, ' ')}</span>
            <span className="font-mono text-[var(--text-primary)] truncate max-w-[120px]">
              {v == null ? '—' : typeof v === 'boolean' ? (v ? 'yes' : 'no') : String(v)}
            </span>
          </div>
        ))}
      </div>
    </div>
  );
}

export default function AgentStatus({ agents, orchestrator }: Props) {
  const agentList = Object.values(agents ?? {});

  return (
    <div className="card">
      <div className="flex items-center gap-2 mb-3">
        <Bot size={16} className="text-[var(--blue)]" />
        <h2 className="text-sm font-semibold text-[var(--text-primary)] uppercase tracking-wider">
          Agent Status
        </h2>
        {orchestrator && (
          <span className={`ml-auto text-[10px] px-2 py-0.5 rounded-full ${orchestrator.running ? 'badge-green' : 'badge-red'}`}>
            {orchestrator.running ? '● LIVE' : '○ STOPPED'}
          </span>
        )}
      </div>

      {orchestrator && (
        <div className="mb-3 p-2 rounded-lg text-[11px] space-y-1"
             style={{ background: 'var(--bg-primary)', border: '1px solid var(--border)' }}>
          <div className="flex justify-between">
            <span className="text-[var(--text-muted)]">Cycles</span>
            <span className="font-mono text-[var(--text-primary)]">{orchestrator.cycle_count}</span>
          </div>
          {orchestrator.last_error && (
            <div className="text-red-400 truncate">⚠ {orchestrator.last_error}</div>
          )}
        </div>
      )}

      <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
        {agentList.map((a) => (
          <AgentCard key={a.name} agent={a} />
        ))}
      </div>
    </div>
  );
}
