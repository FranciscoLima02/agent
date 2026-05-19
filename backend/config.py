from pydantic_settings import BaseSettings
from typing import List, Optional


class Settings(BaseSettings):
    # KRONOS: PATCH_1 concurrent-side caps for new entries
    KRONOS_MAX_CONCURRENT_SHORTS: int = 6
    KRONOS_MAX_CONCURRENT_LONGS: int = 6
    # KRONOS: PATCH_2 force close on mature bleeding reversals
    KRONOS_REVERSAL_FORCE_CLOSE_LOSS_PROGRESS: float = 0.12  # [KRONOS PATCH B] lowered to reduce late bleeding_hard triggers
    openai_api_key: str = ""
    mexc_api_key: str = ""
    mexc_api_secret: str = ""
    trading_symbol: str = "BTC_USDT"
    trading_symbols: str = "ALL"
    max_symbols_per_cycle: int = 25
    universe_selector_enabled: bool = True
    universe_exclude_non_crypto_markets: bool = True
    universe_blacklist_symbols: str = ""
    universe_always_include_symbols: str = "BTC_USDT,ETH_USDT,SOL_USDT,BNB_USDT,XRP_USDT,AVAX_USDT,LINK_USDT,DOGE_USDT,ADA_USDT"
    mexc_request_timeout_seconds: float = 5.0
    mexc_max_retries: int = 2
    mexc_retry_delay_seconds: float = 0.25
    symbol_market_data_error_threshold: int = 1
    symbol_market_data_cooldown_seconds: int = 1800
    symbol_510_quarantine_seconds: int = 21600
    symbol_510_quarantine_state_file: str = "db/symbol_510_quarantine.json"
    paper_trading: bool = True
    paper_initial_equity: float = 10000.0
    paper_enforce_kill_switch: bool = True
    allow_live_trading: bool = False
    live_min_closed_trades: int = 100
    live_min_win_rate: float = 0.52
    live_max_capital_risk: float = 0.005
    live_max_leverage: int = 3
    max_daily_loss_pct: float = 0.03
    max_unrealised_loss_pct: float = 0.03
    max_portfolio_notional_pct: float = 1.0
    max_symbol_notional_pct: float = 0.35
    reconciliation_required_for_live: bool = True
    alert_webhook_url: str = ""
    alert_heartbeat_minutes: int = 15
    agent_api_token: str = ""
    max_capital_risk: float = 0.005
    max_loss_per_trade_pct: float = 0.0005
    max_single_trade_loss_usdt: float = 3.0
    max_margin_per_trade_pct: float = 0.12
    max_trade_notional_pct: float = 0.25
    max_trade_notional_usdt: float = 30.0
    risk_net_edge_gate_enabled: bool = False
    risk_min_net_edge_pct: float = 0.0010
    risk_min_net_reward_risk: float = 1.10
    risk_min_expected_value_pct: float = 0.0002
    kelly_fractional_multiplier: float = 0.25
    kelly_probe_fraction: float = 0.008
    min_sl_pct_floor: float = 0.15
    ai_trade_manager_enabled: bool = True
    ai_trade_manager_min_confidence: float = 0.65
    ai_trade_manager_discovery_min_age_seconds: int = 300
    # Stability audit: restore faster protection and reduce time spent in dead trades.
    break_even_trigger_pct: float = 0.25
    break_even_min_cost_multiple: float = 1.03
    break_even_min_net_profit_usdt: float = 0.30
    trailing_profit_trigger_pct: float = 0.40
    trailing_giveback_pct: float = 0.20
    trailing_protect_min_net_profit_usdt: float = 0.35
    min_hold_seconds: float = 600.0
    position_time_stop_minutes: int = 35
    position_time_stop_min_progress_pct: float = 0.40
    toxic_hour_short_guard_enabled: bool = False
    toxic_hour_short_hours: str = "1,2,3,4,5,6"
    toxic_hour_short_min_setup_quality: float = 0.82
    toxic_hour_short_min_volume_ratio: float = 1.20
    position_manage_every_n_symbols: int = 5
    position_manage_interval_seconds: float = 5.0
    default_leverage: int = 5
    min_leverage: int = 3
    max_leverage: int = 10
    paper_max_leverage: int = 7
    cycle_interval_seconds: int = 300
    retrain_every_n_trades: int = 50
    min_training_samples: int = 5
    min_confidence: float = 0.60
    tp_percent: float = 0.7
    sl_percent: float = 0.35
    min_reward_risk: float = 1.6
    min_signal_strength: float = 0.18
    min_directional_score: float = 0.22
    ev_trade_threshold: float = 0.0005
    higher_timeframe_filter_mode: str = "soft"
    min_volume_ratio: float = 0.25
    min_ml_win_probability: float = 0.35
    min_historical_win_rate: float = 0.42
    min_quality_volume_ratio: float = 0.65
    open_interest_gate_enabled: bool = False
    open_interest_min_ratio: float = 0.015
    open_interest_strong_ratio: float = 0.05
    open_interest_funding_min_ratio: float = 0.01
    min_quality_atr_pct: float = 0.0002
    max_quality_atr_pct: float = 0.012
    paper_discovery_enabled: bool = True
    paper_discovery_max_per_cycle: int = 5
    paper_discovery_max_idle_minutes: int = 30
    paper_discovery_starvation_min_cycles: int = 10
    paper_discovery_starvation_min_setup_quality: float = 0.70
    paper_discovery_starvation_min_volume_ratio: float = 0.65
    paper_discovery_min_strategy_confidence: int = 70
    paper_discovery_min_setup_quality: float = 0.72
    paper_discovery_min_volume_ratio: float = 0.85
    paper_discovery_min_hold_confidence: float = 0.55
    paper_discovery_min_price_change_pct: float = 0.05
    paper_discovery_max_price_change_pct: float = 0.48
    paper_discovery_risk_multiplier: float = 0.20
    paper_kronos_probe_enabled: bool = True
    paper_kronos_probe_min_confidence: float = 0.70
    paper_kronos_probe_min_edge_multiple: float = 1.5
    paper_kronos_probe_min_volume_ratio: float = 0.10
    paper_kronos_probe_min_setup_quality: float = 0.55
    paper_kronos_probe_setup_bypass_quality: float = 0.05
    paper_kronos_probe_risk_multiplier: float = 0.08
    paper_discovery_block_action_win_rate: float = 0.22
    paper_discovery_block_symbol_win_rate: float = 0.20
    paper_discovery_action_min_samples: int = 20
    paper_discovery_symbol_min_samples: int = 3
    reversal_check_enabled: bool = True
    reversal_min_opposite_score: float = 0.54
    reversal_min_score_edge: float = 0.08
    reversal_min_confidence: float = 0.62
    strategy_candidate_enabled: bool = True
    strategy_candidate_min_confidence: int = 75
    max_atr_pct: float = 0.012
    min_atr_pct: float = 0.00015
    atr_tp_multiplier: float = 2.2
    atr_sl_multiplier: float = 1.1
    min_tp_percent: float = 0.35
    max_tp_percent: float = 1.2
    min_sl_percent: float = 0.18
    max_sl_percent: float = 0.65
    maker_taker_fee: float = 0.0006
    maker_fee: float = 0.0004
    taker_fee: float = 0.0006
    active_fee_profile: str = "mexc_futures_api_current"
    use_limit_orders: bool = False
    limit_order_passive_ticks: int = 2
    limit_order_offset_pct: float = 0.0002
    limit_order_timeout_seconds: int = 30
    slippage_pct: float = 0.0002
    paper_entry_offset_pct: float = 0.005
    paper_latency_enabled: bool = True
    paper_latency_order_submit_ms_min: int = 80
    paper_latency_order_submit_ms_max: int = 180
    paper_latency_cancel_submit_ms_min: int = 60
    paper_latency_cancel_submit_ms_max: int = 140
    paper_latency_fill_ack_ms_min: int = 20
    paper_latency_fill_ack_ms_max: int = 60
    paper_latency_cancel_race_probability: float = 0.05
    mexc_default_maintenance_margin_rate: float = 0.004
    mexc_liquidation_fee_rate: float = 0.005
    setup_quality_action_fallback_hard_veto_min_samples: int = 60
    max_open_positions: int = 999999
    paper_max_open_positions: int = 999999
    max_consecutive_losses: int = 5
    circuit_breaker_cooldown_minutes: int = 120
    paper_circuit_breaker_soft_mode: bool = True
    paper_circuit_breaker_min_setup_quality: float = 0.72
    paper_circuit_breaker_min_volume_ratio: float = 0.85
    paper_circuit_breaker_min_strategy_confidence: int = 75
    paper_circuit_breaker_risk_multiplier: float = 0.05
    decision_mode: str = "hybrid"
    llm_provider: str = "disabled"
    openai_model: str = "gpt-5.4-nano"
    local_openai_base_url: str = "http://localhost:11434/v1"
    local_openai_api_key: str = "ollama"
    local_openai_model: str = "qwen2.5:7b-instruct"
    post_close_analysis_enabled: bool = True
    post_close_openai_learning_enabled: bool = False
    post_close_openai_model: str = ""
    post_close_analysis_window_seconds: int = 900
    post_close_analysis_limit_per_cycle: int = 12
    early_entry_favorable_threshold_pct: float = 0.003
    kronos_enabled: bool = True
    kronos_brain_enabled: bool = True
    kronos_brain_min_confidence: float = 0.60
    kronos_brain_min_edge_pct: float = 0.0015
    kronos_brain_min_rr: float = 1.20
    kronos_vwap_filter_enabled: bool = False
    kronos_volume_spike_max_ratio: float = 3.0
    max_entry_atr_pct: float = 0.015
    kronos_profitability_guard_enabled: bool = True
    kronos_profitability_rr_min: float = 1.5
    kronos_profitability_rr_max: float = 8.0
    kronos_profitability_min_tp_cost_multiple: float = 4.5
    atr_sl_guard_enabled: bool = True
    atr_sl_min_multiple: float = 1.8
    setup_quality_clean_cutoff_trade_id: int = 587
    setup_quality_freeze_until_clean_trades: int = 100
    kronos_brain_min_volume_ratio: float = 0.05
    kronos_brain_risk_multiplier: float = 0.12
    kronos_brain_take_profit_capture: float = 0.85
    kronos_brain_stop_loss_buffer: float = 0.85
    kronos_brain_min_tp_cost_multiple: float = 3.0
    kronos_brain_discovery_min_tp_cost_multiple: float = 2.0
    kronos_brain_discovery_risk_multiplier: float = 0.04
    kronos_brain_wide_sl_threshold_pct: float = 0.45
    kronos_brain_wide_sl_risk_multiplier: float = 0.50
    kronos_brain_max_loss_to_avg_win_ratio: float = 0.65
    kronos_manager_min_age_seconds: int = 120
    kronos_post_loss_symbol_cooldown_seconds: int = 240  # [KRONOS PATCH E] cooldown por símbolo após close por perda
    kronos_min_traction_mfe_pct: float = 0.0008  # [KRONOS PATCH F] MFE mínimo esperado no período de observação
    kronos_max_early_mae_pct: float = 0.0015  # [KRONOS PATCH F] MAE máximo tolerado no período de observação
    kronos_min_traction_observation_seconds: int = 300  # [KRONOS PATCH F] janela mínima antes de aplicar filtro de tracção
    kronos_manager_min_edge_cost_multiple: float = 2.5
    kronos_manager_min_loss_progress: float = 0.20  # [KRONOS PATCH B] lowered to reduce late bleeding_hard triggers
    kronos_model_id: str = "NeoQuasar/Kronos-base"
    kronos_tokenizer_id: str = "NeoQuasar/Kronos-Tokenizer-base"
    kronos_timeframe: str = "1h"
    kronos_lookback: int = 96
    kronos_pred_len: int = 6
    kronos_sample_count: int = 1
    kronos_cache_seconds: int = 300
    late_short_guard_enabled: bool = True
    late_short_guard_min_drop_pct: float = 0.15
    late_short_guard_max_rsi: float = 45.0
    late_short_guard_min_setup_quality: float = 0.70
    late_short_guard_min_volume_ratio: float = 0.80
    kronos_prefetch_symbols_per_cycle: int = 0
    kronos_min_abs_return_pct: float = 0.0015
    kronos_min_confidence: float = 0.58
    kronos_max_forecast_path_pct: float = 0.08
    kronos_rr_adverse_floor_pct: float = 0.002
    kronos_max_context: int = 512
    kronos_temperature: float = 1.0
    kronos_top_p: float = 0.9
    kronos_device: str = ""

    @property
    def symbol_list(self) -> List[str]:
        raw = self.trading_symbols or self.trading_symbol
        if raw.strip().upper() == "ALL":
            return ["ALL"]
        symbols = []
        for item in raw.split(","):
            symbol = item.strip().upper()
            if not symbol:
                continue
            if symbol not in symbols:
                symbols.append(symbol)
        return symbols or [self.trading_symbol]

    @staticmethod
    def parse_symbol_csv(raw: str) -> List[str]:
        symbols: List[str] = []
        for item in (raw or "").split(","):
            symbol = item.strip().upper()
            if symbol and symbol not in symbols:
                symbols.append(symbol)
        return symbols

    class Config:
        env_file = ".env"
        extra = "ignore"


settings = Settings()


# PAPER_REALISM: FIX_9 fee profiles
FEE_PROFILES = {
    "mexc_futures_api_current": {
        "maker": 0.0004,
        "taker": 0.0006,
        "liquidation": 0.005,
        "funding_interval_hours": 8,
    },
    "mexc_futures_retail_ui": {
        "maker": 0.0000,
        "taker": 0.0002,
        "liquidation": 0.005,
        "funding_interval_hours": 8,
    },
}


def get_active_fee_profile() -> dict:
    return FEE_PROFILES.get(settings.active_fee_profile, FEE_PROFILES["mexc_futures_api_current"])


def fee_profile_value(key: str, default: float = 0.0) -> float:
    value = get_active_fee_profile().get(key, default)
    try:
        return float(value)
    except Exception:
        return float(default)


def effective_max_open_positions() -> int:
    if settings.paper_trading:
        return settings.paper_max_open_positions
    return settings.max_open_positions


# PAPER_REALISM: PATCH_8a thin compatibility wrapper over existing latency settings.
PAPER_LATENCY_CONFIG = {
    "enabled": settings.paper_latency_enabled,
    "order_submit_ms": (
        settings.paper_latency_order_submit_ms_min,
        settings.paper_latency_order_submit_ms_max,
    ),
    "cancel_submit_ms": (
        settings.paper_latency_cancel_submit_ms_min,
        settings.paper_latency_cancel_submit_ms_max,
    ),
    "fill_ack_ms": (
        settings.paper_latency_fill_ack_ms_min,
        settings.paper_latency_fill_ack_ms_max,
    ),
    "cancel_race_probability": settings.paper_latency_cancel_race_probability,
}


# PAPER_REALISM: PATCH_8b spec-aligned alias for the active fee profile name.
ACTIVE_FEE_PROFILE = settings.active_fee_profile
