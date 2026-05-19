'use client';

import React from 'react';
import { Cpu, CheckCircle2, XCircle, MinusCircle, PauseCircle } from 'lucide-react';
import { confidenceColor } from '@/lib/utils';

interface Decision {
  action: string;
  confidence: number;
  setup_confidence?: number | null;
  openai_confidence?: number | null;
  calibration?: {
    ml_win_probability?: number;
    historical_win_rate?: number;
    volume_ratio?: number;
    atr_pct?: number;
    gates?: string[];
    setup_quality_score?: number;
    setup_sample_count?: number;
    setup_expectancy?: number;
    setup_risk_multiplier?: number;
  } | null;
  reason: string;
}

interface SetupQuality {
  approved: boolean;
  quality_score: number;
  historical_win_rate: number;
  expectancy: number;
  sample_count: number;
  matched_scope: string;
  risk_multiplier: number;
  confidence_adjustment: number;
  reason: string;
  profile?: Record<string, any>;
}

interface Risk {
  approved: boolean;
  reason: string;
  leverage: number;
  position_size: number;
  tp_price: number;
  sl_price: number;
  risk_amount: number;
  kelly_fraction: number;
}

interface Props {
  decision: Decision | null;
  setupQuality?: SetupQuality | null;
  risk: Risk | null;
}

function ActionIcon({ action }: { action: string }) {
  if (action === 'long')  return <CheckCircle2 size={14} className="text-emerald-400" />;
  if (action === 'short') return <XCircle      size={14} className="text-red-400" />;
  if (action === 'close') return <MinusCircle  size={14} className="text-yellow-400" />;
  return <PauseCircle size={14} className="text-blue-400" />;
}

export default function DecisionPanel({ decision, setupQuality, risk }: Props) {
  const setupConfidence = decision?.setup_confidence ?? decision?.confidence ?? 0;
  const finalConfidence = decision?.confidence ?? 0;
  const mlProbability = decision?.calibration?.ml_win_probability;
  const historicalWinRate = decision?.calibration?.historical_win_rate;
  const calibrationGates = decision?.calibration?.gates ?? [];
  const setupScore = setupQuality?.quality_score ?? decision?.calibration?.setup_quality_score;
  const setupRiskMultiplier = setupQuality?.risk_multiplier ?? decision?.calibration?.setup_risk_multiplier;
  const setupExpectancy = setupQuality?.expectancy ?? decision?.calibration?.setup_expectancy;
  const setupSamples = setupQuality?.sample_count ?? decision?.calibration?.setup_sample_count;

  return (
    <div className="card space-y-3">
      <div className="flex items-center gap-2">
        <Cpu size={16} className="text-[var(--purple)]" />
        <h2 className="text-sm font-semibold text-[var(--text-primary)] uppercase tracking-wider">
          AI Decision
        </h2>
      </div>

      {decision ? (
        <>
          <div className="flex items-center gap-3 p-3 rounded-lg"
               style={{ background: 'var(--bg-secondary)', border: '1px solid var(--border)' }}>
            <ActionIcon action={decision.action} />
            <div className="flex-1">
              <div className="flex items-center gap-2">
                <span className={`text-sm font-bold uppercase ${
                  decision.action === 'long'  ? 'text-emerald-400' :
                  decision.action === 'short' ? 'text-red-400' :
                  decision.action === 'hold'  ? 'text-blue-400' : 'text-yellow-400'
                }`}>
                  {decision.action}
                </span>
                <span className={`text-xs font-mono ${confidenceColor(finalConfidence)}`}>
                  {(finalConfidence * 100).toFixed(0)}% final
                </span>
              </div>
              {decision.reason && (
                <p className="text-[10px] text-[var(--text-muted)] mt-0.5 italic">&ldquo;{decision.reason}&rdquo;</p>
              )}
            </div>
          </div>

          {/* Confidence bar */}
          <div className="space-y-1">
            <div className="flex justify-between text-[10px] text-[var(--text-muted)]">
              <span>Final confidence</span>
              <span className={confidenceColor(finalConfidence)}>
                {(finalConfidence * 100).toFixed(1)}%
              </span>
            </div>
            <div className="h-1.5 rounded-full overflow-hidden" style={{ background: 'var(--bg-secondary)' }}>
              <div
                className="h-full rounded-full transition-all duration-700"
                style={{
                  width: `${(finalConfidence * 100).toFixed(1)}%`,
                  background: finalConfidence >= 0.75 ? 'var(--green)' :
                              finalConfidence >= 0.6  ? 'var(--yellow)' : 'var(--red)',
                }}
              />
            </div>
          </div>

          <div className="grid grid-cols-2 gap-2 text-[10px] sm:grid-cols-4">
            <QualityMetric label="Setup" value={`${(setupConfidence * 100).toFixed(0)}%`} />
            <QualityMetric label="Final" value={`${(finalConfidence * 100).toFixed(0)}%`} tone={finalConfidence >= 0.6 ? 'green' : 'red'} />
            <QualityMetric label="ML Prob" value={mlProbability == null ? '—' : `${(mlProbability * 100).toFixed(0)}%`} tone={(mlProbability ?? 0) >= 0.35 ? 'green' : 'red'} />
            <QualityMetric label="Hist WR" value={historicalWinRate == null ? '—' : `${(historicalWinRate * 100).toFixed(0)}%`} tone={(historicalWinRate ?? 0) >= 0.42 ? 'green' : 'red'} />
          </div>

          {calibrationGates.length > 0 && (
            <div className="rounded-lg border border-[rgba(255,68,102,0.25)] bg-[rgba(255,68,102,0.08)] p-2">
              <div className="mb-1 text-[10px] uppercase tracking-wider text-red-300">
                Quality gates blocking trade
              </div>
              <div className="space-y-0.5">
                {calibrationGates.slice(0, 4).map((gate) => (
                  <div key={gate} className="text-[10px] text-[var(--text-muted)]">
                    {gate}
                  </div>
                ))}
              </div>
            </div>
          )}

          {(setupQuality || setupScore != null) && (
            <div
              className={`rounded-lg border p-2 ${
                setupQuality?.approved === false
                  ? 'border-[rgba(255,68,102,0.25)] bg-[rgba(255,68,102,0.08)]'
                  : 'border-[rgba(0,224,106,0.16)] bg-[rgba(0,224,106,0.06)]'
              }`}
            >
              <div className="mb-2 flex items-center justify-between gap-2">
                <span className="text-[10px] uppercase tracking-wider text-[var(--text-muted)]">
                  Setup history
                </span>
                <span className={`text-[10px] font-mono ${
                  setupQuality?.approved === false ? 'text-red-300' : 'text-emerald-300'
                }`}>
                  {setupQuality?.approved === false ? 'blocked' : 'active'}
                </span>
              </div>
              <div className="grid grid-cols-2 gap-2 text-[10px] sm:grid-cols-4">
                <QualityMetric
                  label="Quality"
                  value={setupScore == null ? '—' : `${(setupScore * 100).toFixed(0)}%`}
                  tone={(setupScore ?? 0) >= 0.55 ? 'green' : 'red'}
                />
                <QualityMetric
                  label="Samples"
                  value={setupSamples == null ? '—' : String(setupSamples)}
                />
                <QualityMetric
                  label="Expectancy"
                  value={setupExpectancy == null ? '—' : setupExpectancy.toFixed(2)}
                  tone={(setupExpectancy ?? 0) >= 0 ? 'green' : 'red'}
                />
                <QualityMetric
                  label="Size Adj"
                  value={setupRiskMultiplier == null ? '—' : `${(setupRiskMultiplier * 100).toFixed(0)}%`}
                  tone={(setupRiskMultiplier ?? 1) >= 1 ? 'green' : (setupRiskMultiplier ?? 1) < 0.5 ? 'red' : 'neutral'}
                />
              </div>
              {setupQuality?.reason && (
                <p className="mt-2 line-clamp-3 text-[10px] text-[var(--text-muted)]">
                  {setupQuality.reason}
                </p>
              )}
            </div>
          )}
        </>
      ) : (
        <div className="flex items-center justify-center h-12 rounded-lg text-xs text-[var(--text-muted)]"
             style={{ background: 'var(--bg-secondary)', border: '1px dashed var(--border)' }}>
          Awaiting decision...
        </div>
      )}

      {/* Risk params */}
      {risk && (
        <div className="p-3 rounded-lg space-y-2"
             style={{ background: 'var(--bg-secondary)', border: `1px solid ${risk.approved ? 'rgba(0,224,106,0.2)' : 'rgba(255,68,102,0.2)'}` }}>
          <div className="flex items-center gap-2">
            <span className={`text-[10px] px-2 py-0.5 rounded-full ${risk.approved ? 'badge-green' : 'badge-red'}`}>
              {risk.approved ? '✓ Risk OK' : '✗ Vetoed'}
            </span>
            {!risk.approved && (
              <span className="text-[10px] text-red-400 italic truncate">{risk.reason}</span>
            )}
          </div>
          {risk.approved && (
            <div className="grid grid-cols-2 gap-x-4 gap-y-1 text-[10px]">
              {[
                ['Leverage',  `${risk.leverage}x`],
                ['Size',      risk.position_size?.toFixed(4)],
                ['Risk $',    risk.risk_amount?.toFixed(2)],
                ['Kelly f',   `${(risk.kelly_fraction * 100).toFixed(2)}%`],
                ['TP',        risk.tp_price?.toFixed(2)],
                ['SL',        risk.sl_price?.toFixed(2)],
              ].map(([k, v]) => (
                <div key={k} className="flex justify-between">
                  <span className="text-[var(--text-muted)]">{k}</span>
                  <span className="font-mono text-[var(--text-primary)]">{v}</span>
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function QualityMetric({
  label,
  value,
  tone = 'neutral',
}: {
  label: string;
  value: string;
  tone?: 'green' | 'red' | 'neutral';
}) {
  const toneClass =
    tone === 'green' ? 'text-emerald-400' :
    tone === 'red' ? 'text-red-400' :
    'text-[var(--text-primary)]';

  return (
    <div className="rounded-md border border-[rgba(255,255,255,0.06)] bg-[rgba(10,14,26,0.45)] px-2 py-1.5">
      <div className="text-[9px] uppercase tracking-wider text-[var(--text-muted)]">{label}</div>
      <div className={`font-mono text-[11px] ${toneClass}`}>{value}</div>
    </div>
  );
}
