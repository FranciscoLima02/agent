"""
Universe selection for cycle scanning.

This is intentionally conservative: it only filters obviously unsuitable symbols
before market-data/Kronos work starts. It does not change strategy decisions,
position sizing, exits, or accounting.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Sequence, Set, Tuple


NON_CRYPTO_EXACT_SYMBOLS: Set[str] = {
    "XAUT_USDT",
    "SILVER_USDT",
    "USOIL_USDT",
    "UKOIL_USDT",
    "SPX500_USDT",
    "NAS100_USDT",
    "JP225_USDT",
    "EUR_USDT",
    "JPY_USDT",
    "GBP_USDT",
    "AUD_USDT",
    "CAD_USDT",
    "CHF_USDT",
    "TRY_USDT",
    "BRL_USDT",
    "COPPER_USDT",
    "XPT_USDT",
    "XPD_USDT",
    "NGAS_USDT",
}

STRUCTURAL_BLACKLIST_SYMBOLS: Set[str] = {
    "1000BONK_USDT",
    "G_USDT",
}


@dataclass
class UniverseSelection:
    symbols: List[str]
    next_offset: int
    diagnostics: Dict[str, object] = field(default_factory=dict)


class UniverseSelector:
    def __init__(
        self,
        *,
        enabled: bool = True,
        exclude_non_crypto_markets: bool = True,
        blacklist_symbols: Iterable[str] = (),
        always_include_symbols: Iterable[str] = (),
    ):
        self.enabled = enabled
        self.exclude_non_crypto_markets = exclude_non_crypto_markets
        self.blacklist_symbols = {
            self._normalize(symbol)
            for symbol in blacklist_symbols
            if symbol
        } | STRUCTURAL_BLACKLIST_SYMBOLS
        self.always_include_symbols = [
            self._normalize(symbol)
            for symbol in always_include_symbols
            if symbol
        ]

    @staticmethod
    def _normalize(symbol: str) -> str:
        return str(symbol or "").strip().upper()

    @staticmethod
    def _dedupe(symbols: Iterable[str]) -> List[str]:
        seen: Set[str] = set()
        result: List[str] = []
        for symbol in symbols:
            normalized = UniverseSelector._normalize(symbol)
            if not normalized or normalized in seen:
                continue
            seen.add(normalized)
            result.append(normalized)
        return result

    @staticmethod
    def _is_usdt_perp_symbol(symbol: str) -> bool:
        return symbol.endswith("_USDT")

    @staticmethod
    def _is_non_crypto_market(symbol: str) -> bool:
        return symbol.endswith("STOCK_USDT") or symbol in NON_CRYPTO_EXACT_SYMBOLS

    def _filter(
        self,
        symbols: Sequence[str],
        *,
        is_cooldown: Callable[[str], bool],
    ) -> Tuple[List[str], Dict[str, int]]:
        counters = {
            "input": len(symbols),
            "duplicate_or_blank": 0,
            "not_usdt_perp": 0,
            "blacklisted": 0,
            "non_crypto_market": 0,
            "cooldown": 0,
            "eligible": 0,
        }
        normalized_symbols = self._dedupe(symbols)
        counters["duplicate_or_blank"] = max(0, len(symbols) - len(normalized_symbols))

        eligible: List[str] = []
        for symbol in normalized_symbols:
            if not self._is_usdt_perp_symbol(symbol):
                counters["not_usdt_perp"] += 1
                continue
            if symbol in self.blacklist_symbols:
                counters["blacklisted"] += 1
                continue
            if self.exclude_non_crypto_markets and self._is_non_crypto_market(symbol):
                counters["non_crypto_market"] += 1
                continue
            if is_cooldown(symbol):
                counters["cooldown"] += 1
                continue
            eligible.append(symbol)

        counters["eligible"] = len(eligible)
        return eligible, counters

    def select(
        self,
        symbols: Sequence[str],
        *,
        limit: int,
        offset: int,
        preferred_symbols: Iterable[str] = (),
        improve_symbols: Iterable[str] = (),
        is_cooldown: Callable[[str], bool] = lambda _symbol: False,
    ) -> UniverseSelection:
        if not self.enabled:
            deduped = self._dedupe(symbols)
            if limit <= 0 or len(deduped) <= limit:
                return UniverseSelection(deduped, offset, {"enabled": False, "eligible": len(deduped)})
            safe_offset = offset % len(deduped)
            rotated = deduped[safe_offset:] + deduped[:safe_offset]
            return UniverseSelection(rotated[:limit], (safe_offset + limit) % len(deduped), {
                "enabled": False,
                "eligible": len(deduped),
            })

        eligible, counters = self._filter(symbols, is_cooldown=is_cooldown)
        if not eligible:
            return UniverseSelection([], offset, {"enabled": True, **counters, "selected": 0})

        if limit <= 0:
            selected = eligible
            next_offset = offset
        else:
            safe_offset = offset % len(eligible)
            rotated = eligible[safe_offset:] + eligible[:safe_offset]
            improve = {self._normalize(symbol) for symbol in improve_symbols if symbol}
            preferred = [
                symbol for symbol in self._dedupe([
                    *self.always_include_symbols,
                    *list(preferred_symbols),
                ])
                if symbol in eligible
            ]
            core = [symbol for symbol in rotated if symbol not in improve]
            improvement = [symbol for symbol in rotated if symbol in improve]
            ordered = preferred + [symbol for symbol in core + improvement if symbol not in preferred]
            selected = ordered[:limit]
            next_offset = (safe_offset + limit) % len(eligible)

        return UniverseSelection(
            selected,
            next_offset,
            {
                "enabled": True,
                **counters,
                "selected": len(selected),
                "limit": limit,
                "offset": offset,
                "next_offset": next_offset,
            },
        )
