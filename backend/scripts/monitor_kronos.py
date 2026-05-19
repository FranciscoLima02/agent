#!/usr/bin/env python3
"""
Live terminal monitor for Kronos manager behavior.

Run:
    python backend/scripts/monitor_kronos.py
"""

from __future__ import annotations

import os
import re
import sys
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Deque, Dict, Iterable, List, Optional, Tuple

try:
    from colorama import Fore, Style, init as colorama_init
except Exception:  # pragma: no cover - graceful fallback
    Fore = Style = None

    def colorama_init(*args, **kwargs):
        return None


ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = ROOT / "backend"
DEFAULT_LOG = ROOT / "logs" / "app.log"

EVENT_SHORT_CAP = "SHORT_CAP"
EVENT_LONG_CAP = "LONG_CAP"
EVENT_STRONG_REVERSAL = "STRONG_REVERSAL"
EVENT_REVERSAL_DEFER = "REVERSAL_DEFER"
EVENT_STILL_ALLOWS = "STILL_ALLOWS"
EVENT_INVENTORY = "INVENTORY"
EVENT_LIQUIDATION = "LIQUIDATION"
EVENT_LOSS_PROGRESS = "LOSS_PROGRESS"

ROLLING_WINDOW_SECONDS = 300
HIGH_LOSS_WINDOW_SECONDS = 120
REFRESH_SECONDS = 2.0

LOG_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),")
SYMBOL_RE = re.compile(r"\b([A-Z0-9]{2,}_USDT)\b")
LOSS_PROGRESS_RE = re.compile(r"loss_progress=(\d+(?:\.\d+)?)%")
AGE_SECONDS_RE = re.compile(r"age=(\d+(?:\.\d+)?)s")
AGE_MINUTES_RE = re.compile(r"age=(\d+(?:\.\d+)?)m(?:in)?\b", re.IGNORECASE)
PNL_RE = re.compile(r"pnl\s*=?\s*(-?\d+(?:\.\d+)?)")
OPEN_RE = re.compile(r"open(?:_now)?\s*[:=]\s*(\d+)", re.IGNORECASE)
SHORT_RE = re.compile(r"short(?:_open|s)?\s*[:=]\s*(\d+)", re.IGNORECASE)
LONG_RE = re.compile(r"long(?:_open|s)?\s*[:=]\s*(\d+)", re.IGNORECASE)
AVG_AGE_RE = re.compile(r"avg_age(?:_min)?\s*[:=]\s*(\d+(?:\.\d+)?)", re.IGNORECASE)


@dataclass
class Event:
    ts: float
    type: str
    line: str
    symbol: Optional[str] = None
    loss_progress: Optional[float] = None
    age_minutes: Optional[float] = None
    pnl: Optional[float] = None


@dataclass
class InventorySnapshot:
    open_count: Optional[int] = None
    short_count: Optional[int] = None
    long_count: Optional[int] = None
    avg_age_minutes: Optional[float] = None


class MonitorState:
    def __init__(self) -> None:
        self.started_at = time.time()
        self.events: Deque[Event] = deque(maxlen=500)
        self.window_events: Deque[Event] = deque()
        self.high_loss_positions: Dict[str, Event] = {}
        self.inventory = InventorySnapshot()

    def add_event(self, event: Event) -> None:
        now = event.ts
        self.events.append(event)
        self.window_events.append(event)
        while self.window_events and now - self.window_events[0].ts > ROLLING_WINDOW_SECONDS:
            self.window_events.popleft()
        if event.loss_progress is not None and event.symbol:
            self.high_loss_positions[event.symbol] = event
        self._prune_high_loss(now)

    def _prune_high_loss(self, now: float) -> None:
        stale = [
            symbol
            for symbol, event in self.high_loss_positions.items()
            if now - event.ts > HIGH_LOSS_WINDOW_SECONDS
        ]
        for symbol in stale:
            self.high_loss_positions.pop(symbol, None)

    def counts_last_5m(self) -> Dict[str, int]:
        counts = {
            EVENT_SHORT_CAP: 0,
            EVENT_LONG_CAP: 0,
            EVENT_STRONG_REVERSAL: 0,
            EVENT_REVERSAL_DEFER: 0,
            EVENT_STILL_ALLOWS: 0,
        }
        for event in self.window_events:
            if event.type in counts:
                counts[event.type] += 1
        return counts

    def summary_counts(self) -> Tuple[int, int, int]:
        short_caps = sum(1 for event in self.events if event.type == EVENT_SHORT_CAP)
        long_caps = sum(1 for event in self.events if event.type == EVENT_LONG_CAP)
        force_closes = sum(1 for event in self.events if event.type == EVENT_STRONG_REVERSAL)
        defers = sum(1 for event in self.events if event.type == EVENT_REVERSAL_DEFER)
        return short_caps + long_caps, force_closes, defers


def _style(text: str, *styles: str) -> str:
    if Fore is None or Style is None:
        return text
    prefix = "".join(styles)
    return f"{prefix}{text}{Style.RESET_ALL}"


def discover_log_file() -> Path:
    candidates: List[Path] = []
    config_text = ""
    main_text = ""

    config_py = BACKEND_DIR / "config.py"
    main_py = BACKEND_DIR / "main.py"

    if config_py.exists():
        config_text = config_py.read_text(encoding="utf-8", errors="ignore")
        for pattern in (
            r'LOG_FILE\s*[:=]\s*["\']([^"\']+)["\']',
            r'log_file\s*[:=]\s*["\']([^"\']+)["\']',
        ):
            match = re.search(pattern, config_text)
            if match:
                candidates.append((ROOT / match.group(1)).resolve())

    if main_py.exists():
        main_text = main_py.read_text(encoding="utf-8", errors="ignore")
        for pattern in (
            r'filename\s*=\s*["\']([^"\']+\.log)["\']',
            r'["\']([^"\']+\.log)["\']',
        ):
            for match in re.finditer(pattern, main_text):
                raw = match.group(1)
                if raw.endswith(".log"):
                    candidates.append((ROOT / raw).resolve())

    # Existing repo-local reality before default fallback.
    candidates.extend(
        [
            (ROOT / "backend" / "backend.log").resolve(),
            (ROOT / "logs" / "app.log").resolve(),
        ]
    )

    seen = set()
    unique_candidates: List[Path] = []
    for candidate in candidates:
        if candidate not in seen:
            seen.add(candidate)
            unique_candidates.append(candidate)

    for candidate in unique_candidates:
        if candidate.exists():
            return candidate

    return DEFAULT_LOG


def parse_timestamp(line: str) -> float:
    match = LOG_TS_RE.match(line)
    if not match:
        return time.time()
    try:
        dt = datetime.strptime(match.group(1), "%Y-%m-%d %H:%M:%S")
        return dt.timestamp()
    except Exception:
        return time.time()


def extract_symbol(line: str) -> Optional[str]:
    match = SYMBOL_RE.search(line)
    return match.group(1) if match else None


def extract_loss_progress(line: str) -> Optional[float]:
    match = LOSS_PROGRESS_RE.search(line)
    if not match:
        return None
    try:
        return float(match.group(1)) / 100.0
    except Exception:
        return None


def extract_age_minutes(line: str) -> Optional[float]:
    seconds_match = AGE_SECONDS_RE.search(line)
    if seconds_match:
        try:
            return float(seconds_match.group(1)) / 60.0
        except Exception:
            return None
    minutes_match = AGE_MINUTES_RE.search(line)
    if minutes_match:
        try:
            return float(minutes_match.group(1))
        except Exception:
            return None
    return None


def extract_pnl(line: str) -> Optional[float]:
    match = PNL_RE.search(line)
    if not match:
        return None
    try:
        return float(match.group(1))
    except Exception:
        return None


def classify_line(line: str) -> List[Event]:
    lower = line.lower()
    ts = parse_timestamp(line)
    symbol = extract_symbol(line)
    loss_progress = extract_loss_progress(line)
    age_minutes = extract_age_minutes(line)
    pnl = extract_pnl(line)
    events: List[Event] = []

    if "short_cap_reached" in lower:
        events.append(Event(ts, EVENT_SHORT_CAP, line, symbol=symbol))
    if "long_cap_reached" in lower:
        events.append(Event(ts, EVENT_LONG_CAP, line, symbol=symbol))
    if "strong_reversal=yes" in lower:
        events.append(
            Event(
                ts,
                EVENT_STRONG_REVERSAL,
                line,
                symbol=symbol,
                loss_progress=loss_progress,
                age_minutes=age_minutes,
                pnl=pnl,
            )
        )
    if "close deferred" in lower and "cost buffer" in lower:
        events.append(
            Event(
                ts,
                EVENT_REVERSAL_DEFER,
                line,
                symbol=symbol,
                loss_progress=loss_progress,
                age_minutes=age_minutes,
                pnl=pnl,
            )
        )
    if "kronos still allows open short" in lower:
        events.append(
            Event(
                ts,
                EVENT_STILL_ALLOWS,
                line,
                symbol=symbol,
                loss_progress=loss_progress,
                age_minutes=age_minutes,
            )
        )
    if "open_now" in lower or "short_open" in lower:
        events.append(Event(ts, EVENT_INVENTORY, line))
    if "liquidat" in lower:
        events.append(Event(ts, EVENT_LIQUIDATION, line, symbol=symbol))
    if loss_progress is not None:
        events.append(
            Event(
                ts,
                EVENT_LOSS_PROGRESS,
                line,
                symbol=symbol,
                loss_progress=loss_progress,
                age_minutes=age_minutes,
            )
        )
    return events


def update_inventory(snapshot: InventorySnapshot, line: str) -> None:
    open_match = OPEN_RE.search(line)
    short_match = SHORT_RE.search(line)
    long_match = LONG_RE.search(line)
    avg_age_match = AVG_AGE_RE.search(line)
    if open_match:
        snapshot.open_count = int(open_match.group(1))
    if short_match:
        snapshot.short_count = int(short_match.group(1))
    if long_match:
        snapshot.long_count = int(long_match.group(1))
    if avg_age_match:
        snapshot.avg_age_minutes = float(avg_age_match.group(1))


def tail_lines(path: Path, start_at_end: bool = True) -> Iterable[str]:
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        if start_at_end:
            handle.seek(0, os.SEEK_END)
        while True:
            line = handle.readline()
            if line:
                yield line.rstrip("\n")
                continue
            time.sleep(0.2)


def format_event_line(event: Event) -> str:
    ts_text = datetime.fromtimestamp(event.ts).strftime("%H:%M:%S")
    symbol = event.symbol or "-"
    extra = ""
    if event.type == EVENT_REVERSAL_DEFER and event.pnl is not None:
        extra = f" pnl={event.pnl:.3f}"
    elif event.loss_progress is not None:
        extra = f" loss={event.loss_progress:.0%}"
    return f"{ts_text}  {event.type:<15} {symbol:<10}{extra}"


def color_for_event(event_type: str, text: str) -> str:
    if Fore is None or Style is None:
        return text
    if event_type in {EVENT_SHORT_CAP, EVENT_LONG_CAP}:
        return _style(text, Fore.YELLOW, Style.BRIGHT)
    if event_type == EVENT_STRONG_REVERSAL:
        return _style(text, Fore.GREEN, Style.BRIGHT)
    if event_type == EVENT_REVERSAL_DEFER:
        return _style(text, Fore.YELLOW)
    if event_type == EVENT_STILL_ALLOWS:
        return _style(text, Style.DIM)
    if event_type == EVENT_LIQUIDATION:
        return _style(text, Fore.RED, Style.BRIGHT)
    return text


def color_for_inventory(shorts: Optional[int], text: str) -> str:
    if shorts is not None and shorts > 10:
        return _style(text, Fore.RED, Style.BRIGHT)
    return text


def color_for_loss(loss_progress: float, text: str) -> str:
    if Fore is None or Style is None:
        return text
    if loss_progress >= 0.50:
        return _style(text, Fore.RED, Style.BRIGHT)
    if loss_progress >= 0.15:
        return _style(text, Fore.YELLOW, Style.BRIGHT)
    return _style(text, Fore.GREEN)


def fit_line(content: str, width: int = 58) -> str:
    trimmed = content[:width].ljust(width)
    return f"║  {trimmed}║"


def render_dashboard(state: MonitorState) -> str:
    now = time.time()
    state._prune_high_loss(now)
    counts = state.counts_last_5m()
    current_time = datetime.now().strftime("%H:%M:%S")
    inv = state.inventory
    open_text = (
        f"open: {inv.open_count if inv.open_count is not None else '?'}   "
        f"shorts: {inv.short_count if inv.short_count is not None else '?'}   "
        f"longs: {inv.long_count if inv.long_count is not None else '?'}   "
        f"avg_age: {inv.avg_age_minutes if inv.avg_age_minutes is not None else '?'} min"
    )
    open_text = color_for_inventory(inv.short_count, open_text)

    recent_high_loss = sorted(
        (
            event for event in state.high_loss_positions.values()
            if event.loss_progress is not None and event.symbol
        ),
        key=lambda event: event.loss_progress or 0.0,
        reverse=True,
    )[:5]

    last_events = list(state.events)[-5:][::-1]

    lines = [
        "╔══════════════════════════════════════════════════════════╗",
        f"║           KRONOS LIVE MONITOR  —  {current_time}              ║",
        "╠══════════════════════════════════════════════════════════╣",
        fit_line("INVENTORY"),
        fit_line(open_text),
        "╠══════════════════════════════════════════════════════════╣",
        fit_line("CAP HITS (last 5 min)"),
        fit_line(
            f"short_cap: {counts[EVENT_SHORT_CAP]}   long_cap: {counts[EVENT_LONG_CAP]}"
        ),
        "╠══════════════════════════════════════════════════════════╣",
        fit_line("REVERSALS (last 5 min)"),
        fit_line(
            f"force_close: {counts[EVENT_STRONG_REVERSAL]}   "
            f"deferred: {counts[EVENT_REVERSAL_DEFER]}   "
            f"still_allows: {counts[EVENT_STILL_ALLOWS]}"
        ),
        "╠══════════════════════════════════════════════════════════╣",
        fit_line("HIGH LOSS_PROGRESS (>= 50%)"),
    ]

    if recent_high_loss:
        for event in recent_high_loss:
            age_text = f" age={event.age_minutes:.0f}min" if event.age_minutes is not None else ""
            row = f"{event.symbol:<10} {event.loss_progress:.0%} short{age_text}"
            lines.append(fit_line(color_for_loss(event.loss_progress or 0.0, row)))
    else:
        lines.append(fit_line("No recent high-loss positions"))

    lines.extend(
        [
            "╠══════════════════════════════════════════════════════════╣",
            fit_line("LAST 5 EVENTS"),
        ]
    )
    if last_events:
        for event in last_events:
            lines.append(fit_line(color_for_event(event.type, format_event_line(event))))
    else:
        lines.append(fit_line("Waiting for matching log events..."))

    lines.append("╚══════════════════════════════════════════════════════════╝")
    return "\n".join(lines)


def main() -> int:
    colorama_init(autoreset=True)
    log_path = discover_log_file()
    if not log_path.exists():
        print(
            f"Log file not found. Checked discovered/default path: {log_path}",
            file=sys.stderr,
        )
        return 1

    state = MonitorState()
    last_render = 0.0

    try:
        for line in tail_lines(log_path, start_at_end=True):
            events = classify_line(line)
            if not events:
                now = time.time()
                if now - last_render >= REFRESH_SECONDS:
                    print("\033[2J\033[H" + render_dashboard(state), end="", flush=True)
                    last_render = now
                continue

            for event in events:
                if event.type == EVENT_INVENTORY:
                    update_inventory(state.inventory, line)
                state.add_event(event)

            now = time.time()
            if now - last_render >= REFRESH_SECONDS:
                print("\033[2J\033[H" + render_dashboard(state), end="", flush=True)
                last_render = now
    except KeyboardInterrupt:
        watched = int(time.time() - state.started_at)
        cap_hits, force_closes, defers = state.summary_counts()
        print()
        print(
            f"Monitor stopped. Watched {watched}s. "
            f"CAP hits: {cap_hits}. Force closes: {force_closes}. Defers: {defers}."
        )
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
