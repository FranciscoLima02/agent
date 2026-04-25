from pydantic_settings import BaseSettings
from typing import Optional


class Settings(BaseSettings):
    openai_api_key: str = ""
    mexc_api_key: str = ""
    mexc_api_secret: str = ""
    trading_symbol: str = "BTC_USDT"
    paper_trading: bool = True
    max_capital_risk: float = 0.02
    default_leverage: int = 5
    min_leverage: int = 3
    max_leverage: int = 10
    cycle_interval_seconds: int = 60
    retrain_every_n_trades: int = 50
    min_confidence: float = 0.72
    tp_percent: float = 0.7
    sl_percent: float = 0.35
    min_reward_risk: float = 1.6
    min_signal_strength: float = 0.52
    min_volume_ratio: float = 0.8
    max_atr_pct: float = 0.012
    min_atr_pct: float = 0.0008
    atr_tp_multiplier: float = 2.2
    atr_sl_multiplier: float = 1.1
    min_tp_percent: float = 0.35
    max_tp_percent: float = 1.2
    min_sl_percent: float = 0.18
    max_sl_percent: float = 0.65
    maker_taker_fee: float = 0.0006
    slippage_pct: float = 0.0002
    max_open_positions: int = 1
    openai_model: str = "gpt-4o-mini"

    class Config:
        env_file = ".env"
        extra = "ignore"


settings = Settings()
