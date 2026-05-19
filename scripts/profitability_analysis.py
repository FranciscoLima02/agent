#!/usr/bin/env python3
"""
Reproducible profitability report for the paper/live trade SQLite database.

The script reads a fixed SQLite file, optionally copies the current database to a
timestamped snapshot first, then computes aggregate trading metrics without
touching strategy or execution code.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import shutil
import sqlite3
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "backend" / "db" / "trades.db"


def as_float(value: Any) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def load_json_dict(value: Any) -> Dict[str, Any]:
    if isinstance(value, dict):
        return value
    if not value:
        return {}
    try:
        parsed = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def decision_calibration(row: Dict[str, Any]) -> Dict[str, Any]:
    indicators = load_json_dict(row.get("indicators"))
    calibration = indicators.get("decision_calibration") or {}
    return calibration if isinstance(calibration, dict) else {}


def exit_reason(row: Dict[str, Any]) -> str:
    stored = str(row.get("exit_reason") or "").strip()
    if stored:
        return stored
    text = str(row.get("reason") or "").lower()
    for reason in (
        "stop_loss",
        "take_profit",
        "kronos_manager_close",
        "max_loss_stop",
        "trailing_profit_protect",
        "break_even_protect",
        "time_stop_no_progress",
    ):
        if f"closed by {reason}" in text:
            return reason
    return "other"


def confidence_bucket(row: Dict[str, Any]) -> str:
    confidence = as_float(row.get("signal_confidence") or row.get("confidence"))
    bucket = math.floor(confidence * 10.0) / 10.0
    return f"{bucket:.1f}-{bucket + 0.099:.1f}"


def rr_bucket(row: Dict[str, Any]) -> str:
    rr = row.get("rr_at_entry") or decision_calibration(row).get("kronos_path_rr")
    if rr is None:
        return "unknown"
    rr_value = as_float(rr)
    if rr_value < 2.0:
        return "rr<2"
    if rr_value < 4.0:
        return "rr2-4"
    if rr_value < 8.0:
        return "rr4-8"
    return "rr>=8"


def hold_time_bucket(row: Dict[str, Any]) -> str:
    minutes = as_float(row.get("hold_minutes"))
    if minutes <= 0:
        minutes = as_float(row.get("duration_seconds")) / 60.0
    if minutes < 5:
        return "<5m"
    if minutes < 15:
        return "5-15m"
    if minutes < 30:
        return "15-30m"
    if minutes < 60:
        return "30-60m"
    return ">=60m"


def timeframe_bucket(row: Dict[str, Any]) -> str:
    timeframe = row.get("timeframe")
    if timeframe:
        return str(timeframe)
    calibration = decision_calibration(row)
    forecast = calibration.get("kronos_forecast") or {}
    if isinstance(forecast, dict):
        timeframe = forecast.get("timeframe")
        if timeframe:
            return str(timeframe)
    return "not_stored"


def pct_distance_bucket(row: Dict[str, Any], field: str) -> str:
    value = as_float(row.get(field))
    if value <= 0:
        return "unknown"
    if value < 0.005:
        return "<0.5%"
    if value < 0.01:
        return "0.5-1%"
    if value < 0.02:
        return "1-2%"
    if value < 0.04:
        return "2-4%"
    return ">=4%"


def sl_atr_bucket(row: Dict[str, Any]) -> str:
    value = as_float(row.get("sl_atr_ratio_at_entry"))
    if value <= 0:
        return "unknown"
    if value < 1.0:
        return "<1x"
    if value < 1.5:
        return "1-1.5x"
    if value < 2.0:
        return "1.5-2x"
    return ">=2x"


def sl_guard_bucket(row: Dict[str, Any]) -> str:
    return "guarded" if int(row.get("sl_guard_triggered") or 0) else "not_guarded"


def gross_profit(rows: Iterable[Dict[str, Any]]) -> float:
    return sum(max(as_float(row.get("pnl")), 0.0) for row in rows)


def gross_loss_abs(rows: Iterable[Dict[str, Any]]) -> float:
    return abs(sum(min(as_float(row.get("pnl")), 0.0) for row in rows))


def summarize_rows(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    wins = [row for row in rows if row.get("outcome") == "win"]
    losses = [row for row in rows if row.get("outcome") == "loss"]
    gross_wins = gross_profit(rows)
    gross_losses = gross_loss_abs(rows)
    gross_pnl = sum(as_float(row.get("gross_pnl")) for row in rows)
    fees = sum(as_float(row.get("fees")) for row in rows)
    net_pnl = sum(as_float(row.get("pnl")) for row in rows)
    hold_minutes = [
        as_float(row.get("hold_minutes")) or as_float(row.get("duration_seconds")) / 60.0
        for row in rows
    ]
    avg_hold_minutes = sum(hold_minutes) / len(hold_minutes) if hold_minutes else 0.0
    avg_mfe_pct = sum(as_float(row.get("mfe_pct")) for row in rows) / len(rows) if rows else 0.0
    avg_mae_pct = sum(as_float(row.get("mae_pct")) for row in rows) / len(rows) if rows else 0.0
    avg_stop_loss_pct = sum(as_float(row.get("stop_loss_pct")) for row in rows) / len(rows) if rows else 0.0
    avg_take_profit_pct = sum(as_float(row.get("take_profit_pct")) for row in rows) / len(rows) if rows else 0.0

    return {
        "trades": len(rows),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": len(wins) / len(rows) if rows else 0.0,
        "gross_pnl": gross_pnl,
        "fees": fees,
        "net_pnl": net_pnl,
        "avg_pnl": net_pnl / len(rows) if rows else 0.0,
        "avg_win": gross_wins / len(wins) if wins else 0.0,
        "avg_loss": -gross_losses / len(losses) if losses else 0.0,
        "avg_hold_minutes": avg_hold_minutes,
        "avg_mfe_pct": avg_mfe_pct,
        "avg_mae_pct": avg_mae_pct,
        "avg_stop_loss_pct": avg_stop_loss_pct,
        "avg_take_profit_pct": avg_take_profit_pct,
        "profit_factor": gross_wins / gross_losses if gross_losses else None,
        "fees_pct_of_abs_gross_pnl": fees / abs(gross_pnl) if gross_pnl else None,
        "stop_loss_count": sum(1 for row in rows if exit_reason(row) == "stop_loss"),
        "stop_loss_rate": (
            sum(1 for row in rows if exit_reason(row) == "stop_loss") / len(rows)
            if rows else 0.0
        ),
    }


def max_drawdown_and_losing_streak(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    cumulative = 0.0
    peak = 0.0
    max_drawdown = 0.0
    current_losing_streak = 0
    largest_losing_streak = 0

    for row in rows:
        pnl = as_float(row.get("pnl"))
        cumulative += pnl
        peak = max(peak, cumulative)
        max_drawdown = max(max_drawdown, peak - cumulative)

        if pnl <= 0:
            current_losing_streak += 1
            largest_losing_streak = max(largest_losing_streak, current_losing_streak)
        else:
            current_losing_streak = 0

    return {
        "max_drawdown": max_drawdown,
        "largest_losing_streak": largest_losing_streak,
    }


def group_by(rows: List[Dict[str, Any]], key_fn: Callable[[Dict[str, Any]], str]) -> List[Dict[str, Any]]:
    groups: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for row in rows:
        groups[str(key_fn(row))].append(row)

    output = []
    for key, grouped_rows in groups.items():
        summary = summarize_rows(grouped_rows)
        summary["bucket"] = key
        output.append(summary)

    return sorted(output, key=lambda item: (-item["trades"], item["bucket"]))


def read_closed_trades(db_path: Path) -> List[Dict[str, Any]]:
    if not db_path.exists():
        raise FileNotFoundError(f"Database not found: {db_path}")

    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT *
            FROM trades
            WHERE outcome IN ('win', 'loss')
            ORDER BY timestamp ASC, id ASC
            """
        ).fetchall()
    return [dict(row) for row in rows]


def create_snapshot(db_path: Path, output_dir: Path) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    snapshot = output_dir / f"trades-snapshot-{stamp}.db"
    shutil.copy2(db_path, snapshot)
    return snapshot


def parse_filter_time(value: Optional[str]) -> Optional[float]:
    if not value:
        return None
    try:
        return float(value)
    except ValueError:
        pass

    normalized = value.replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(normalized).timestamp()
    except ValueError as exc:
        raise ValueError(
            f"Invalid time filter '{value}'. Use a Unix timestamp or ISO datetime."
        ) from exc


def apply_filters(
    rows: List[Dict[str, Any]],
    *,
    since_id: Optional[int] = None,
    until_id: Optional[int] = None,
    since_time: Optional[float] = None,
    until_time: Optional[float] = None,
) -> List[Dict[str, Any]]:
    filtered = rows
    if since_id is not None:
        filtered = [row for row in filtered if int(row.get("id") or 0) >= since_id]
    if until_id is not None:
        filtered = [row for row in filtered if int(row.get("id") or 0) <= until_id]
    if since_time is not None:
        filtered = [row for row in filtered if as_float(row.get("timestamp")) >= since_time]
    if until_time is not None:
        filtered = [row for row in filtered if as_float(row.get("timestamp")) <= until_time]
    return filtered


def build_report(
    db_path: Path,
    *,
    since_id: Optional[int] = None,
    until_id: Optional[int] = None,
    since_time: Optional[float] = None,
    until_time: Optional[float] = None,
) -> Dict[str, Any]:
    all_rows = read_closed_trades(db_path)
    rows = apply_filters(
        all_rows,
        since_id=since_id,
        until_id=until_id,
        since_time=since_time,
        until_time=until_time,
    )
    overall = summarize_rows(rows)
    overall.update(max_drawdown_and_losing_streak(rows))
    return {
        "database": str(db_path),
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "source_closed_trades": len(all_rows),
        "filters": {
            "since_id": since_id,
            "until_id": until_id,
            "since_time": since_time,
            "until_time": until_time,
        },
        "overall": overall,
        "groups": {
            "by_leverage": group_by(rows, lambda row: str(row.get("leverage") or "unknown")),
            "by_symbol": group_by(rows, lambda row: str(row.get("symbol") or "unknown")),
            "by_outcome": group_by(rows, lambda row: str(row.get("outcome") or "unknown")),
            "by_confidence_bucket": group_by(rows, confidence_bucket),
            "by_rr_bucket": group_by(rows, rr_bucket),
            "by_hold_time_bucket": group_by(rows, hold_time_bucket),
            "by_stop_loss_pct_bucket": group_by(rows, lambda row: pct_distance_bucket(row, "stop_loss_pct")),
            "by_take_profit_pct_bucket": group_by(rows, lambda row: pct_distance_bucket(row, "take_profit_pct")),
            "by_sl_atr_bucket": group_by(rows, sl_atr_bucket),
            "by_sl_guard": group_by(rows, sl_guard_bucket),
            "by_exit_reason": group_by(rows, exit_reason),
            "by_timeframe": group_by(rows, timeframe_bucket),
        },
    }


def fmt_number(value: Any, digits: int = 4) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, int):
        return str(value)
    try:
        return f"{float(value):.{digits}f}"
    except (TypeError, ValueError):
        return str(value)


def fmt_pct(value: Any) -> str:
    if value is None:
        return "n/a"
    return f"{float(value) * 100:.2f}%"


def print_group(title: str, rows: List[Dict[str, Any]], limit: Optional[int] = None) -> None:
    selected = rows[:limit] if limit else rows
    print(f"\n{title}")
    print("-" * len(title))
    print(f"{'bucket':<22} {'n':>5} {'win%':>8} {'net':>12} {'gross':>12} {'fees':>10} {'PF':>8} {'stop%':>8} {'hold':>8}")
    for row in selected:
        print(
            f"{str(row['bucket'])[:22]:<22} "
            f"{row['trades']:>5} "
            f"{fmt_pct(row['win_rate']):>8} "
            f"{fmt_number(row['net_pnl']):>12} "
            f"{fmt_number(row['gross_pnl']):>12} "
            f"{fmt_number(row['fees']):>10} "
            f"{fmt_number(row['profit_factor']):>8} "
            f"{fmt_pct(row['stop_loss_rate']):>8} "
            f"{fmt_number(row['avg_hold_minutes'], 1):>8}"
        )


def print_report(report: Dict[str, Any], symbol_limit: int) -> None:
    overall = report["overall"]
    print("Profitability Analysis")
    print("======================")
    print(f"Database: {report['database']}")
    print(f"Generated: {report['generated_at']}")
    if any(value is not None for value in report["filters"].values()):
        print(f"Source closed trades: {report['source_closed_trades']}")
        print(
            "Filters: "
            f"since_id={report['filters']['since_id']} "
            f"until_id={report['filters']['until_id']} "
            f"since_time={report['filters']['since_time']} "
            f"until_time={report['filters']['until_time']}"
        )
    print()
    print(f"Closed trades:          {overall['trades']}")
    print(f"Wins / losses:          {overall['wins']} / {overall['losses']}")
    print(f"Win rate:               {fmt_pct(overall['win_rate'])}")
    print(f"Gross PnL:              {fmt_number(overall['gross_pnl'])}")
    print(f"Fees:                   {fmt_number(overall['fees'])}")
    print(f"Net PnL:                {fmt_number(overall['net_pnl'])}")
    print(f"Profit factor:          {fmt_number(overall['profit_factor'])}")
    print(f"Max drawdown:           {fmt_number(overall['max_drawdown'])}")
    print(f"Largest losing streak:  {overall['largest_losing_streak']}")
    print(f"Average hold time:      {fmt_number(overall['avg_hold_minutes'], 1)} minutes")
    print(f"Average MFE / MAE:      {fmt_pct(overall['avg_mfe_pct'])} / {fmt_pct(overall['avg_mae_pct'])}")
    print(f"Average TP / SL dist:   {fmt_pct(overall['avg_take_profit_pct'])} / {fmt_pct(overall['avg_stop_loss_pct'])}")
    print(f"Fees / abs gross PnL:   {fmt_pct(overall['fees_pct_of_abs_gross_pnl'])}")

    groups = report["groups"]
    print_group("By leverage", groups["by_leverage"])
    print_group("By outcome", groups["by_outcome"])
    print_group("By confidence bucket", groups["by_confidence_bucket"])
    print_group("By RR bucket", groups["by_rr_bucket"])
    print_group("By hold-time bucket", groups["by_hold_time_bucket"])
    print_group("By stop-loss distance", groups["by_stop_loss_pct_bucket"])
    print_group("By take-profit distance", groups["by_take_profit_pct_bucket"])
    print_group("By SL/ATR", groups["by_sl_atr_bucket"])
    print_group("By ATR SL guard", groups["by_sl_guard"])
    print_group("By exit reason", groups["by_exit_reason"])
    print_group("By timeframe", groups["by_timeframe"])
    print_group("Worst symbols", sorted(groups["by_symbol"], key=lambda row: row["net_pnl"])[:symbol_limit])
    print_group("Best symbols", sorted(groups["by_symbol"], key=lambda row: row["net_pnl"], reverse=True)[:symbol_limit])


def export_json(report: Dict[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")


def export_csv(report: Dict[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(
            fh,
            fieldnames=[
                "group",
                "bucket",
                "trades",
                "wins",
                "losses",
                "win_rate",
                "gross_pnl",
                "fees",
                "net_pnl",
                "avg_pnl",
                "avg_win",
                "avg_loss",
                "avg_hold_minutes",
                "avg_mfe_pct",
                "avg_mae_pct",
                "avg_stop_loss_pct",
                "avg_take_profit_pct",
                "profit_factor",
                "fees_pct_of_abs_gross_pnl",
                "stop_loss_count",
                "stop_loss_rate",
            ],
        )
        writer.writeheader()
        for group_name, rows in report["groups"].items():
            for row in rows:
                writer.writerow({"group": group_name, **row})


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Analyze trading profitability from SQLite history.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="SQLite database path.")
    parser.add_argument("--snapshot-out", type=Path, help="Directory where a timestamped DB snapshot will be created before analysis.")
    parser.add_argument("--json-out", type=Path, help="Write full report to JSON.")
    parser.add_argument("--csv-out", type=Path, help="Write grouped report rows to CSV.")
    parser.add_argument("--since-id", type=int, help="Include closed trades with id >= this value.")
    parser.add_argument("--until-id", type=int, help="Include closed trades with id <= this value.")
    parser.add_argument("--since-time", help="Include closed trades at/after this Unix timestamp or ISO datetime.")
    parser.add_argument("--until-time", help="Include closed trades at/before this Unix timestamp or ISO datetime.")
    parser.add_argument("--symbol-limit", type=int, default=15, help="Number of best/worst symbols to print.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    db_path = args.db.resolve()
    if args.snapshot_out:
        db_path = create_snapshot(db_path, args.snapshot_out.resolve())
        print(f"Snapshot created: {db_path}")

    report = build_report(
        db_path,
        since_id=args.since_id,
        until_id=args.until_id,
        since_time=parse_filter_time(args.since_time),
        until_time=parse_filter_time(args.until_time),
    )
    print_report(report, symbol_limit=max(1, args.symbol_limit))

    if args.json_out:
        export_json(report, args.json_out.resolve())
        print(f"\nJSON exported: {args.json_out.resolve()}")
    if args.csv_out:
        export_csv(report, args.csv_out.resolve())
        print(f"CSV exported: {args.csv_out.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
