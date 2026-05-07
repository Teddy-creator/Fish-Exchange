#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import math
import mimetypes
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from urllib.parse import parse_qs, urlparse
import uuid
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


SKILL_ROOT = Path(__file__).resolve().parent.parent
WEB_ROOT = SKILL_ROOT / "web"
DESKTOP_ROOT = SKILL_ROOT / "desktop"
CODEX_HOME = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex")))
STATE_ROOT = CODEX_HOME / "fish-exchange"
EVENTS_ROOT = STATE_ROOT / "events"
SNAPSHOTS_ROOT = STATE_ROOT / "snapshots"
LOGS_ROOT = STATE_ROOT / "logs"


ROLE_BASE = {
    "explorer": {"liquidity": 18, "volatility": 28, "interrupt": 34},
    "worker": {"liquidity": 32, "volatility": 12, "interrupt": 16},
    "reviewer": {"liquidity": 22, "volatility": 18, "interrupt": 24},
    "default": {"liquidity": 20, "volatility": 20, "interrupt": 20},
}

STAGE_MULTIPLIERS = {
    "warming": {"liquidity": 0.5, "volatility": 1.3, "interrupt": 1.25},
    "stable": {"liquidity": 1.0, "volatility": 1.0, "interrupt": 1.0},
    "deep": {"liquidity": 1.2, "volatility": 1.1, "interrupt": 0.9},
    "late": {"liquidity": 1.1, "volatility": 1.25, "interrupt": 1.15},
    "waiting": {"liquidity": 0.3, "volatility": 0.7, "interrupt": 0.4},
    "done": {"liquidity": 0.0, "volatility": 0.0, "interrupt": 0.0},
}

ASSETS = {
    "TITLE-SCAN ETF": {
        "cost": 8,
        "horizon": "1 tick",
        "riskTier": "defensive",
    },
    "COMMENT-SCALP": {
        "cost": 12,
        "horizon": "1-2 ticks",
        "riskTier": "low",
    },
    "DY-SHORT": {
        "cost": 18,
        "horizon": "2-3 ticks",
        "riskTier": "medium",
    },
    "BILI-CLIP": {
        "cost": 30,
        "horizon": "3-5 ticks",
        "riskTier": "medium",
    },
    "MIDFORM LEVERAGE": {
        "cost": 55,
        "horizon": "5-8 ticks",
        "riskTier": "high",
    },
}

LANGUAGE_DEFAULT = "zh-CN"
DEFAULT_SOURCE = "manual"
THREAD_RUNNING_IDLE_SEC = 75
THREAD_ACTIVITY_WARM_SEC = 180
THREAD_ID_LINE_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)
THREAD_ACTIVITY_COLD_SEC = 600
THREAD_FINDER_DEFAULT_LIMIT = 10
THREAD_FINDER_SEARCH_LIMIT = 18
SESSION_INDEX_CACHE: dict[str, Any] = {"stamp": None, "index": {}}
ROLLOUT_ACTIVITY_CACHE: dict[str, dict[str, Any]] = {}
RUNNING_SESSION_RE = re.compile(r"session ID (\d+)")
PROCESS_EXIT_RE = re.compile(r"Process exited with code (\d+)")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def isoformat_z(value: datetime) -> str:
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_dt(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def parse_epochish(value: int | float | str | None) -> datetime:
    if value is None:
        return utc_now()
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return utc_now()
        numeric = float(value)
    else:
        numeric = float(value)
    if numeric > 1e18:
        numeric /= 1e9
    elif numeric > 1e15:
        numeric /= 1e6
    elif numeric > 1e12:
        numeric /= 1e3
    return datetime.fromtimestamp(numeric, tz=timezone.utc)


def read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    with temp_path.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
    os.replace(temp_path, path)


def append_event(event_type: str, message: str, severity: str = "info") -> None:
    event = {
        "id": f"evt-{uuid.uuid4().hex[:8]}",
        "type": event_type,
        "severity": severity,
        "message": message,
        "at": isoformat_z(utc_now()),
    }
    path = EVENTS_ROOT / f"{utc_now().date().isoformat()}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(event, ensure_ascii=False) + "\n")


def load_events(limit: int = 20) -> list[dict[str, Any]]:
    if not EVENTS_ROOT.exists():
        return []
    files = sorted(EVENTS_ROOT.glob("*.jsonl"))
    items: list[dict[str, Any]] = []
    for path in reversed(files):
        with path.open("r", encoding="utf-8") as handle:
            for line in reversed(handle.readlines()):
                line = line.strip()
                if not line:
                    continue
                items.append(json.loads(line))
                if len(items) >= limit:
                    return list(reversed(items))
    return list(reversed(items))


def settings_path() -> Path:
    return STATE_ROOT / "settings.json"


def session_path() -> Path:
    return STATE_ROOT / "current-session.json"


def portfolio_path() -> Path:
    return STATE_ROOT / "portfolio.json"


def agents_path() -> Path:
    return STATE_ROOT / "agents.json"


def latest_snapshot_path() -> Path:
    return SNAPSHOTS_ROOT / "latest-market.json"


def desktop_pid_path() -> Path:
    return STATE_ROOT / "desktop-dev.json"


def desktop_log_path() -> Path:
    return LOGS_ROOT / "desktop-dev.log"


def desktop_build_log_path() -> Path:
    return LOGS_ROOT / "desktop-build.log"


def desktop_release_binary_path() -> Path:
    return DESKTOP_ROOT / "src-tauri" / "target" / "release" / "fish_exchange_desktop"


def desktop_bundle_app_path() -> Path:
    return DESKTOP_ROOT / "src-tauri" / "target" / "release" / "bundle" / "macos" / "Fish Exchange.app"


def default_settings() -> dict[str, Any]:
    return {
        "language": LANGUAGE_DEFAULT,
        "showEnglishTerms": True,
        "refreshMs": 2000,
        "theme": "paper-trading-floor",
        "defaultStyle": "maker",
        "watchThreadIds": [],
        "selectedThreadId": None,
        "boundThreadId": None,
        "boundThreadTitle": None,
        "boundThreadBoundAt": None,
    }


def normalize_thread_ids(values: Any) -> list[str]:
    if not isinstance(values, list):
        return []
    seen: set[str] = set()
    normalized: list[str] = []
    for item in values:
        value = str(item or "").strip()
        if not value or value in seen:
            continue
        seen.add(value)
        normalized.append(value)
    return normalized


def selected_watch_thread_id(settings: dict[str, Any]) -> str | None:
    watch_ids = normalize_thread_ids(settings.get("watchThreadIds"))
    selected = str(settings.get("selectedThreadId") or settings.get("boundThreadId") or "").strip()
    if selected and selected in watch_ids:
        return selected
    if watch_ids:
        return watch_ids[0]
    return None


def short_thread_reference(thread_id: str | None, *, prefix: str = "#") -> str:
    value = str(thread_id or "").strip()
    if not value:
        return f"{prefix}------"
    return f"{prefix}{value[-6:]}"


def thread_reference_label(thread_id: str | None, settings: dict[str, Any] | None = None) -> str:
    value = str(thread_id or "").strip()
    if not value:
        return "未知线程"

    snapshot = settings or {}
    if str(snapshot.get("boundThreadId") or "").strip() == value:
        bound_title = compress_whitespace(str(snapshot.get("boundThreadTitle") or "").strip())
        if bound_title:
            return bound_title

    index = load_session_thread_name_index()
    renamed = compress_whitespace(str(index.get(value, {}).get("threadName") or "").strip())
    if renamed:
        return summarize_thread_title(renamed, fallback=short_thread_reference(value))
    return short_thread_reference(value)


def reconcile_watch_settings(
    settings: dict[str, Any],
    *,
    metadata: dict[str, dict[str, Any]] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    merged = default_settings()
    merged.update(settings)

    watch_ids = normalize_thread_ids(merged.get("watchThreadIds"))
    previous_selected = str(merged.get("selectedThreadId") or merged.get("boundThreadId") or "").strip()
    previous_title = compress_whitespace(str(merged.get("boundThreadTitle") or "").strip()) or None
    selected = previous_selected if previous_selected in watch_ids else (watch_ids[0] if watch_ids else None)

    merged["watchThreadIds"] = watch_ids
    merged["selectedThreadId"] = selected
    merged["boundThreadId"] = selected

    next_title = previous_title if selected == previous_selected else None
    if selected and isinstance(metadata, dict):
        selected_metadata = metadata.get(selected, {})
        if isinstance(selected_metadata, dict):
            resolved_title = compress_whitespace(str(selected_metadata.get("threadTitle") or "").strip()) or None
            if resolved_title:
                next_title = resolved_title

    if not selected:
        merged["boundThreadTitle"] = None
        merged["boundThreadBoundAt"] = None
        return merged

    merged["boundThreadTitle"] = next_title
    if (
        selected != previous_selected
        or (next_title and next_title != previous_title)
        or not str(merged.get("boundThreadBoundAt") or "").strip()
    ):
        merged["boundThreadBoundAt"] = isoformat_z(now or utc_now())
    return merged


def default_codex_monitor() -> dict[str, Any]:
    return {
        "source": "codex-sqlite-thread-sync",
        "status": "local-only",
        "headline": "尚未绑定 Codex 线程。",
        "watchThreadIds": [],
        "selectedThreadId": None,
        "selectedThreadTitle": None,
        "selectedThreadHeadline": None,
        "selectedThreadActivityLabel": None,
        "threads": [],
        "recentThreads": [],
        "boundThreadId": None,
        "boundThreadTitle": None,
        "boundThreadBoundAt": None,
        "lastThreadId": None,
        "lastThreadTitle": None,
        "lastSyncAt": None,
        "lastActivityAt": None,
        "syncWarnings": [],
        "staleThreadIds": [],
        "healthyWatchCount": 0,
        "skippedWatchCount": 0,
        "agentCount": 0,
        "runningCount": 0,
        "waitingCount": 0,
        "doneCount": 0,
    }


def load_settings() -> dict[str, Any]:
    stored = read_json(settings_path(), {})
    merged = default_settings()
    if isinstance(stored, dict):
        merged.update(stored)
    watch_ids = normalize_thread_ids(merged.get("watchThreadIds"))
    legacy_bound = str(merged.get("boundThreadId") or "").strip()
    if legacy_bound and legacy_bound not in watch_ids:
        watch_ids.insert(0, legacy_bound)
    merged["watchThreadIds"] = watch_ids
    return reconcile_watch_settings(merged)


def save_settings(settings: dict[str, Any]) -> None:
    merged = reconcile_watch_settings(settings)
    write_json(settings_path(), merged)


def default_session() -> dict[str, Any]:
    now = isoformat_z(utc_now())
    return {
        "session": {
            "id": f"fish-{uuid.uuid4().hex[:8]}",
            "createdAt": now,
            "updatedAt": now,
            "language": LANGUAGE_DEFAULT,
        },
        "agents": [],
        "market": {
            "liquidity": 0,
            "volatility": 0,
            "interruptRisk": 0,
            "regime": "Risk-Off",
            "mintRate": 0,
            "marketCall": "当前市场尚未开盘，请先登记并行 agent。",
            "orderBook": [],
        },
        "treasury": {
            "balance": 0,
            "mintedToday": 0,
            "spentToday": 0,
            "disciplineRating": 70,
            "lastAccruedAt": now,
        },
        "positions": [],
        "blotter": [],
        "discipline": {
            "score": 70,
            "wins": 0,
            "flats": 0,
            "stops": 0,
            "manuals": 0,
            "avgHoldLabel": "-",
            "sparkline": [70],
            "headline": "账本尚未成交，纪律曲线还没开板。",
        },
        "sessionRecap": {
            "headline": "本轮还没成交，attention book 仍是空仓。",
            "subline": "先等第一笔 fill 再谈纪律。",
        },
        "feed": [],
        "visibleAgents": [],
        "activeAgents": [],
        "agentGroups": [],
        "threadMarkets": [],
        "codexMonitor": default_codex_monitor(),
    }


def resolve_agent(session: dict[str, Any], agent_id: str | None = None, external_id: str | None = None) -> dict[str, Any] | None:
    for agent in session.get("agents", []):
        if agent_id and agent.get("id") == agent_id:
            return agent
        if external_id and agent.get("externalId") == external_id:
            return agent
    return None


def require_agent_lookup(agent_id: str | None, external_id: str | None) -> None:
    if not agent_id and not external_id:
        raise SystemExit("Provide --id or --external-id")


def stage_for_agent(agent: dict[str, Any], uptime_sec: int) -> str:
    lifecycle = agent.get("lifecycle", "running")
    if lifecycle == "done":
        return "done"
    if lifecycle == "waiting":
        return "waiting"
    if uptime_sec < 90:
        return "warming"
    if uptime_sec < 480:
        return "stable"
    if uptime_sec < 1200:
        return "deep"
    return "late"


def inferred_action(role: str, stage: str, lifecycle: str) -> str:
    if lifecycle == "done":
        return "已回包"
    if lifecycle == "waiting":
        return "等待回包"
    role_map = {
        "explorer": "探索代码",
        "worker": "实现中",
        "reviewer": "校验中",
        "default": "处理中",
    }
    if stage == "warming":
        return "热身采样"
    return role_map.get(role, role_map["default"])


def agent_activity_adjustment(agent: dict[str, Any]) -> tuple[int, int, int]:
    kind = str(agent.get("codexActivityKind") or agent.get("activityKind") or "").strip().lower()
    adjustments = {
        "tool-running": (10, 8, -4),
        "turn-open": (4, 14, 18),
        "tool-recent": (7, 10, 11),
        "search-recent": (5, 9, 9),
        "awaiting-instruction": (15, -8, -12),
        "assistant-recent": (12, -6, -10),
        "user-recent": (3, 8, 12),
        "idle": (0, -8, -8),
    }
    return adjustments.get(kind, (0, 0, 0))


def recent_market_shock(events: list[dict[str, Any]]) -> int:
    now = utc_now()
    shock = 0
    for event in reversed(events[-8:]):
        at = parse_dt(event["at"])
        if (now - at).total_seconds() > 60:
            continue
        event_type = event.get("type", "")
        if event_type in {"agent_started", "agent_completed", "force_close"}:
            shock += 8
        elif event_type in {"position_opened", "position_closed", "position_settled"}:
            shock += 3
    return min(shock, 25)


def can_buy(asset: str, market: dict[str, Any], treasury: dict[str, Any]) -> tuple[bool, str]:
    if asset not in ASSETS:
        return False, "未知标的"
    cost = ASSETS[asset]["cost"]
    if treasury["balance"] < cost:
        return False, "鱼票余额不足"
    liquidity = market["liquidity"]
    volatility = market["volatility"]
    interrupt = market["interruptRisk"]
    regime = market["regime"]
    discipline = treasury.get("disciplineRating", 70)

    if asset == "TITLE-SCAN ETF":
        return liquidity >= 10, "流动性不足" if liquidity < 10 else "可买"
    if asset == "COMMENT-SCALP":
        return liquidity >= 20, "流动性不足" if liquidity < 20 else "可买"
    if asset == "DY-SHORT":
        if liquidity < 30:
            return False, "流动性不足"
        if interrupt >= 80:
            return False, "打断风险过高"
        return True, "可买"
    if asset == "BILI-CLIP":
        if liquidity < 50:
            return False, "流动性不足"
        if volatility >= 65 or regime == "Risk-Off":
            return False, "当前市场不允许中仓"
        return True, "可买"
    if asset == "MIDFORM LEVERAGE":
        if regime != "Swing-Open":
            return False, "仅在 Swing-Open 开放"
        if liquidity < 80 or volatility >= 40 or interrupt >= 35:
            return False, "市场条件未达标"
        if discipline < 70:
            return False, "交易纪律不足"
        return True, "可买"
    return False, "未知限制"


def make_order_book(market: dict[str, Any], treasury: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for asset, config in ASSETS.items():
        allowed, reason = can_buy(asset, market, treasury)
        if allowed:
            status = "can-buy"
        elif reason == "鱼票余额不足":
            status = "restricted"
        else:
            status = "blocked"
        rows.append(
            {
                "asset": asset,
                "cost": config["cost"],
                "horizon": config["horizon"],
                "riskTier": config["riskTier"],
                "status": status,
                "reason": reason,
            }
        )
    return rows


def accrue_balance(treasury: dict[str, Any], mint_rate: int, now: datetime) -> None:
    last = parse_dt(treasury.get("lastAccruedAt", isoformat_z(now)))
    elapsed = int((now - last).total_seconds())
    if elapsed < 30:
        return
    ticks = elapsed // 30
    minted = ticks * mint_rate
    treasury["balance"] += minted
    treasury["mintedToday"] += minted
    treasury["lastAccruedAt"] = isoformat_z(last + timedelta(seconds=ticks * 30))


def build_market_call(market: dict[str, Any]) -> str:
    regime = market["regime"]
    liquidity = market["liquidity"]
    volatility = market["volatility"]
    interrupt = market["interruptRisk"]
    signals = market.get("signalSummary", {})
    if signals.get("turnOpenCount", 0) >= 2:
        return "多条新指令同时入场，老板一喊就可能要回桌，先别开重仓。"
    if signals.get("toolRunningCount", 0) >= 2 and interrupt < 45:
        return "后台多线程自动跑命令，鱼票进入稳定产出区，可以轻仓顺势摸一会。"
    if signals.get("awaitingCount", 0) >= 2 and interrupt < 35:
        return "多数线程刚回包并进入等待，新一轮稳定摸鱼窗口正在打开。"
    if regime == "Risk-Off":
        return "打断风险过高，建议观望或只保留最轻的娱乐仓位。"
    if regime == "Scalp-Only":
        return "市场处于高波动区，建议快进快出，只做超短线。"
    if regime == "Swing-Open":
        return "流动性舒展且波动可控，可以试探性增加中久期娱乐资产。"
    if liquidity >= 60 and interrupt < 50:
        return "市场偏多但仍有回包风险，适合短线主导、谨慎滚仓。"
    return f"当前流动性 {liquidity}、波动率 {volatility}、打断风险 {interrupt}，建议保守持仓。"


def style_for_asset(asset: str, regime: str) -> str:
    if asset in {"TITLE-SCAN ETF", "COMMENT-SCALP"}:
        return "maker" if regime == "Risk-Off" else "scalp"
    if asset == "DY-SHORT":
        return "scalp"
    if asset == "BILI-CLIP":
        return "probe"
    return "fantasy"


def compose_strategy_rationale(base: str, clause: str | None = None) -> str:
    base_text = str(base or "").strip().rstrip("。")
    clause_text = str(clause or "").strip().rstrip("。")
    if clause_text:
        return f"{base_text}，{clause_text}。"
    return f"{base_text}。"


def strategy_thread_label(thread: dict[str, Any]) -> str:
    thread_id = str(thread.get("threadId") or "").strip()
    fallback = f"#{thread_id[-6:]}" if thread_id else "某线程"
    title = summarize_thread_title(str(thread.get("threadTitle") or ""), fallback=fallback)
    return summarize_activity_text(title, limit=16)


def thread_market_metric(thread: dict[str, Any], key: str) -> int:
    market = thread.get("market") or {}
    try:
        return int(round(float(market.get(key, 0) or 0)))
    except (TypeError, ValueError):
        return 0


def strategy_support_driver_score(thread: dict[str, Any]) -> int:
    state = str(thread.get("threadState") or "").strip().lower()
    kind = str(thread.get("activityKind") or "").strip().lower()
    confidence = str(thread.get("signalConfidence") or "").strip().lower()
    liquidity = thread_market_metric(thread, "liquidity")
    interrupt = thread_market_metric(thread, "interruptRisk")

    score = 0
    if kind == "tool-running":
        score += 38
    elif kind == "awaiting-instruction":
        score += 28
    elif kind == "assistant-recent":
        score += 22
    elif kind == "tool-recent":
        score += 16
    elif state == "watch":
        score += 14
    elif state == "live":
        score += 10
    elif state == "settled":
        score += 8

    score += liquidity // 6
    score -= interrupt // 10
    score += {"high": 10, "med": 5, "medium": 5, "low": 0}.get(confidence, 4)
    return score


def strategy_risk_driver_score(thread: dict[str, Any]) -> int:
    state = str(thread.get("threadState") or "").strip().lower()
    kind = str(thread.get("activityKind") or "").strip().lower()
    volatility = thread_market_metric(thread, "volatility")
    interrupt = thread_market_metric(thread, "interruptRisk")

    score = 0
    if kind == "turn-open":
        score += 38
    elif kind == "search-recent":
        score += 24
    elif kind == "user-recent":
        score += 18
    elif kind == "tool-running":
        score += 12
    elif kind == "tool-recent":
        score += 10
    elif kind == "awaiting-instruction":
        score += 8

    score += interrupt // 4
    score += volatility // 6
    if state == "live":
        score += 8
    elif state == "watch":
        score += 4
    return score


def strategy_support_driver_phrase(thread: dict[str, Any]) -> str:
    label = strategy_thread_label(thread)
    state = str(thread.get("threadState") or "").strip().lower()
    kind = str(thread.get("activityKind") or "").strip().lower()
    if kind == "tool-running":
        return f"{label} 在跑后台单"
    if kind == "awaiting-instruction":
        return f"{label} 在观察席等回包"
    if kind == "assistant-recent":
        return f"{label} 刚回包"
    if kind == "tool-recent":
        return f"{label} 刚跑完命令"
    if state == "watch":
        return f"{label} 转入 WATCH"
    if state == "settled":
        return f"{label} 已收盘回流鱼票"
    return f"{label} 保持 LIVE"


def strategy_risk_driver_phrase(thread: dict[str, Any]) -> str:
    label = strategy_thread_label(thread)
    kind = str(thread.get("activityKind") or "").strip().lower()
    volatility = thread_market_metric(thread, "volatility")
    interrupt = thread_market_metric(thread, "interruptRisk")
    if kind == "turn-open":
        return f"{label} 刚收新指令"
    if kind == "search-recent":
        return f"{label} 刚检索资料"
    if kind == "user-recent":
        return f"{label} 还在等回复"
    if kind == "tool-running" and interrupt >= 48:
        return f"{label} 跑单偏吵"
    if volatility >= 42 or interrupt >= 52:
        return f"{label} 波动偏高"
    return f"{label} 还在等回包"


def build_strategy_explainability(
    market: dict[str, Any],
    thread_markets: list[dict[str, Any]],
) -> dict[str, Any]:
    signals = market.get("signalSummary", {})
    support_candidates = [
        thread for thread in sorted(thread_markets, key=strategy_support_driver_score, reverse=True)
        if strategy_support_driver_score(thread) >= 18
    ]
    risk_candidates = [
        thread for thread in sorted(thread_markets, key=strategy_risk_driver_score, reverse=True)
        if strategy_risk_driver_score(thread) >= 20
    ]

    support_phrases = [strategy_support_driver_phrase(thread) for thread in support_candidates[:2]]
    risk_phrases = [strategy_risk_driver_phrase(thread) for thread in risk_candidates[:2]]
    support_labels = [strategy_thread_label(thread) for thread in support_candidates[:2]]
    risk_labels = [strategy_thread_label(thread) for thread in risk_candidates[:2]]

    if support_phrases:
        support_summary = "，".join(support_phrases)
    elif signals.get("toolRunningCount", 0) >= 2:
        support_summary = "后台多线程在自动跑单"
    elif signals.get("watchThreads", 0) >= 2 or signals.get("awaitingCount", 0) >= 2:
        support_summary = "多数线程在观察席等下一拍"
    elif signals.get("settledThreads", 0) >= 1:
        support_summary = "已有线程收盘，鱼票在回流"
    else:
        support_summary = ""

    if risk_phrases:
        risk_summary = "，".join(risk_phrases)
    elif signals.get("turnOpenCount", 0) >= 1:
        risk_summary = "有线程刚收新指令，盘面容易插针"
    elif int(market.get("interruptRisk", 0)) >= 55:
        risk_summary = "整体 interrupt risk 偏高"
    elif int(market.get("volatility", 0)) >= 50:
        risk_summary = "盘面波动还没收敛"
    else:
        risk_summary = ""

    return {
        "supportDrivers": support_phrases,
        "riskDrivers": risk_phrases,
        "supportSummary": support_summary,
        "riskSummary": risk_summary,
        "supportAnchor": " / ".join(support_labels),
        "riskAnchor": " / ".join(risk_labels),
    }


def suggestion_rationale(asset: str, market: dict[str, Any], explainability: dict[str, Any] | None = None) -> str:
    regime = market["regime"]
    signals = market.get("signalSummary", {})
    explainability = explainability or {}
    support_anchor = str(explainability.get("supportAnchor") or "").strip()
    risk_anchor = str(explainability.get("riskAnchor") or "").strip()
    if asset == "TITLE-SCAN ETF":
        if signals.get("turnOpenCount", 0) > 0:
            return compose_strategy_rationale("新指令刚进场时最安全的轻仓标的", f"先防 {risk_anchor or '新指令插针'}")
        return compose_strategy_rationale("最轻的现金类娱乐资产", f"适合等 {risk_anchor or '市场'} 回稳")
    if asset == "COMMENT-SCALP":
        if signals.get("toolRunningCount", 0) >= 2:
            return compose_strategy_rationale("后台命令还在跑，适合抓一把超短线评论流", f"顺手对冲 {risk_anchor or '盘面噪音'}")
        return compose_strategy_rationale("防御性最强", f"适合对冲 {risk_anchor or '高波动盘面'}")
    if asset == "DY-SHORT":
        if signals.get("awaitingCount", 0) >= 2:
            return compose_strategy_rationale("多线程在等下一拍，适合吃一口短视频再快速回桌", f"{support_anchor or '观察席'} 正在把短窗托住")
        return compose_strategy_rationale("短线主力资产", f"跟着 {support_anchor or '当前盘面'} 吃一口就走")
    if asset == "BILI-CLIP":
        if signals.get("watchThreads", 0) >= 2 and market.get("interruptRisk", 0) < 40:
            return compose_strategy_rationale("观察席占多数，说明摸鱼窗口更稳定", f"{support_anchor or '这些线程'} 把窗口托到 clip 级别")
        return compose_strategy_rationale("中等久期资产", f"只在 {support_anchor or '波动收敛'} 时试探性建仓")
    if regime == "Swing-Open":
        return compose_strategy_rationale("杠杆长仓，仅在最舒服的盘面里开放", f"前提是 {support_anchor or '流动性'} 继续撑场")
    return compose_strategy_rationale("高风险幻想单，请保持纪律", f"别硬扛 {risk_anchor or '当前波动'}")


def signal_confidence_rank(value: str | None) -> int:
    normalized = str(value or "").strip().lower()
    return {"low": 0, "med": 1, "medium": 1, "high": 2}.get(normalized, 1)


def confidence_rank(value: str | None) -> int:
    return signal_confidence_rank(value)


def thread_signal_confidence(
    agents: list[dict[str, Any]],
    metadata: dict[str, Any] | None = None,
) -> str:
    metadata = metadata or {}
    best = "low"
    for agent in agents:
        candidate = str(
            agent.get("codexSignalConfidence") or agent.get("signalConfidence") or agent.get("confidence") or ""
        ).strip().lower()
        if signal_confidence_rank(candidate) > signal_confidence_rank(best):
            best = candidate
    candidate = str(metadata.get("signalConfidence") or "").strip().lower()
    if signal_confidence_rank(candidate) > signal_confidence_rank(best):
        best = candidate
    if best == "low" and (agents or metadata.get("activityKind")):
        return "medium"
    return best or "medium"


def build_window_plan(
    market: dict[str, Any],
    thread_markets: list[dict[str, Any]] | None = None,
) -> dict[str, str]:
    thread_markets = thread_markets or []
    signals = market.get("signalSummary", {})
    liquidity = int(market.get("liquidity", 0))
    volatility = int(market.get("volatility", 0))
    interrupt = int(market.get("interruptRisk", 0))
    regime = str(market.get("regime") or "").strip()

    high_conf = sum(1 for thread in thread_markets if str(thread.get("signalConfidence") or "").lower() == "high")
    medium_plus_conf = sum(
        1 for thread in thread_markets if signal_confidence_rank(str(thread.get("signalConfidence") or "")) >= 1
    )
    confidence_score = 42
    confidence_score += min(4, int(signals.get("threadCount", 0))) * 5
    confidence_score += high_conf * 8 + medium_plus_conf * 3
    confidence_score += min(3, int(signals.get("awaitingCount", 0))) * 5
    confidence_score += min(2, int(signals.get("toolRunningCount", 0))) * 4
    confidence_score += min(2, int(signals.get("watchThreads", 0))) * 4
    confidence_score += 4 if volatility <= 28 else 0
    confidence_score += 4 if liquidity >= 55 else 0
    confidence_score -= min(2, int(signals.get("turnOpenCount", 0))) * 14
    confidence_score -= min(2, int(signals.get("userRecentCount", 0))) * 8
    confidence_score -= 10 if interrupt >= 45 else 0
    confidence_score -= 12 if interrupt >= 60 else 0
    confidence_score -= 8 if volatility >= 55 else 0
    confidence_score = max(0, min(100, confidence_score))

    if confidence_score >= 72:
        confidence = "HIGH"
        confidence_label = "高"
    elif confidence_score >= 52:
        confidence = "MED"
        confidence_label = "中"
    else:
        confidence = "LOW"
        confidence_label = "低"

    if regime == "Risk-Off" or interrupt >= 72:
        window_band = "NOPE"
        window_band_label = "关盘"
        window_label = "0-15 秒"
        window_note = "现在更像假突破，先别真的点开，顶多扫一眼就撤。"
        window_seconds_min = 0
        window_seconds_max = 15
        seat_size = "FLAT"
        seat_label = "空仓观察"
    elif signals.get("turnOpenCount", 0) >= 2 or interrupt >= 58:
        window_band = "SCALP"
        window_band_label = "秒撤"
        window_label = "20-45 秒"
        window_note = "新指令在插针，适合摸一下就平仓。"
        window_seconds_min = 20
        window_seconds_max = 45
        seat_size = "LIGHT"
        seat_label = "轻仓试单"
    elif signals.get("turnOpenCount", 0) >= 1 and interrupt >= 45:
        window_band = "SCALP"
        window_band_label = "超短窗"
        window_label = "30-75 秒"
        window_note = "盘面还没站稳，一听见动静就该撤。"
        window_seconds_min = 30
        window_seconds_max = 75
        seat_size = "LIGHT"
        seat_label = "轻仓试单"
    elif regime == "Swing-Open" and liquidity >= 68 and volatility < 44 and interrupt < 38:
        window_band = "SWING"
        window_band_label = "舒展窗"
        window_label = "4-8 分钟"
        window_note = "线程大多稳住了，可以试探性多拿一会。"
        window_seconds_min = 240
        window_seconds_max = 480
        seat_size = "PRESS"
        seat_label = "试探加仓"
    elif signals.get("toolRunningCount", 0) >= 2 and interrupt < 50:
        window_band = "CLIP"
        window_band_label = "跑单窗"
        window_label = "90 秒-3 分钟"
        window_note = "后台在自动跑命令，够你完整刷完一段 clip。"
        window_seconds_min = 90
        window_seconds_max = 180
        seat_size = "HALF"
        seat_label = "半仓持有"
    elif (signals.get("awaitingCount", 0) >= 2 or signals.get("watchThreads", 0) >= 2) and interrupt < 46:
        window_band = "CLIP"
        window_band_label = "短窗"
        window_label = "1-3 分钟"
        window_note = "多数线程在等下一拍，空档比较整齐。"
        window_seconds_min = 60
        window_seconds_max = 180
        seat_size = "HALF" if interrupt < 38 and volatility < 35 else "LIGHT"
        seat_label = "半仓持有" if seat_size == "HALF" else "轻仓试单"
    else:
        window_band = "SCALP"
        window_band_label = "超短窗"
        window_label = "45-90 秒"
        window_note = "盘面还有点晃，适合快进快出。"
        window_seconds_min = 45
        window_seconds_max = 90
        seat_size = "LIGHT"
        seat_label = "轻仓试单"

    return {
        "windowBand": window_band,
        "windowBandLabel": window_band_label,
        "windowLabel": window_label,
        "windowNote": window_note,
        "windowSecondsMin": window_seconds_min,
        "windowSecondsMax": window_seconds_max,
        "seatSize": seat_size,
        "seatLabel": seat_label,
        "confidence": confidence,
        "confidenceLabel": confidence_label,
    }


def build_strategy_desk(
    market: dict[str, Any],
    treasury: dict[str, Any],
    positions: list[dict[str, Any]],
    thread_markets: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    regime = market["regime"]
    signals = market.get("signalSummary", {})
    thread_markets = thread_markets or []
    window_plan = build_window_plan(market, thread_markets)
    explainability = build_strategy_explainability(market, thread_markets)
    lead_threads = [strategy_thread_label(thread) for thread in thread_markets if thread.get("threadState") in {"live", "watch"}][:2]

    if signals.get("turnOpenCount", 0) >= 2:
        headline = "新指令密集进场，盘面随时回头，只适合摸一下就撤。"
        ordering = ["TITLE-SCAN ETF", "COMMENT-SCALP", "DY-SHORT"]
    elif signals.get("turnOpenCount", 0) >= 1 and market["interruptRisk"] >= 45:
        headline = "有线程刚收新指令，盘面还不够稳，先按超短线处理。"
        ordering = ["TITLE-SCAN ETF", "COMMENT-SCALP", "DY-SHORT"]
    elif signals.get("toolRunningCount", 0) >= 2 and market["interruptRisk"] < 50:
        headline = "后台多线程自动跑单，鱼票在稳定产出，可试探性拉长一点久期。"
        ordering = ["DY-SHORT", "BILI-CLIP", "COMMENT-SCALP", "TITLE-SCAN ETF"]
    elif window_plan["windowBand"] == "CLIP":
        headline = "多数线程在等下一拍，稳定摸鱼窗口已经打开。"
        ordering = ["BILI-CLIP", "DY-SHORT", "COMMENT-SCALP", "TITLE-SCAN ETF"]
    elif regime == "Risk-Off":
        headline = "盘面过脆，建议空仓观察或只保留一笔轻仓。"
        ordering = ["TITLE-SCAN ETF", "COMMENT-SCALP", "DY-SHORT"]
    elif regime == "Scalp-Only":
        headline = "高波动盘，只打 1-2 tick 的快单。"
        ordering = ["COMMENT-SCALP", "TITLE-SCAN ETF", "DY-SHORT"]
    elif regime == "Swing-Open":
        headline = "流动性充足且波动收敛，可以试探性拉长持仓。"
        ordering = ["BILI-CLIP", "DY-SHORT", "MIDFORM LEVERAGE", "COMMENT-SCALP"]
    else:
        headline = "短线偏多，优先考虑轻仓快进快出。"
        ordering = ["DY-SHORT", "COMMENT-SCALP", "BILI-CLIP", "TITLE-SCAN ETF"]

    open_assets = {position["asset"] for position in positions if position.get("status") == "open"}
    rows = {row["asset"]: row for row in market["orderBook"]}
    suggestions = []
    for asset in ordering:
        row = rows.get(asset)
        if row is None or row["status"] != "can-buy":
            continue
        suggestions.append(
            {
                "asset": asset,
                "style": style_for_asset(asset, regime),
                "cost": row["cost"],
                "horizon": row["horizon"],
                "rationale": suggestion_rationale(asset, market, explainability),
                "alreadyOpen": asset in open_assets,
            }
        )
        if len(suggestions) >= 3:
            break

    if not suggestions:
        suggestions.append(
            {
                "asset": "NO-TRADE",
                "style": "flat",
                "cost": 0,
                "horizon": "-",
                "rationale": "当前盘面不支持新开仓，建议观望。",
                "alreadyOpen": False,
            }
        )

    preferred = suggestions[0]["style"] if suggestions else "flat"
    if lead_threads:
        headline = f"{headline} 关注：{' / '.join(lead_threads)}。"
    return {
        "headline": headline,
        "preferredStyle": preferred,
        "suggestions": suggestions,
        "supportSummary": explainability["supportSummary"],
        "riskSummary": explainability["riskSummary"],
        "supportDrivers": explainability["supportDrivers"],
        "riskDrivers": explainability["riskDrivers"],
        "openCount": len(open_assets),
        "balance": treasury.get("balance", 0),
        **window_plan,
    }


def window_band_rank(value: str | None) -> int:
    normalized = str(value or "").strip().upper()
    return {"NOPE": 0, "SCALP": 1, "CLIP": 2, "SWING": 3}.get(normalized, 1)


def seat_size_rank(value: str | None) -> int:
    normalized = str(value or "").strip().upper()
    return {"FLAT": 0, "LIGHT": 1, "HALF": 2, "PRESS": 3}.get(normalized, 1)


def asset_hold_cap_seconds(asset: str) -> int:
    return {
        "TITLE-SCAN ETF": 45,
        "COMMENT-SCALP": 75,
        "DY-SHORT": 120,
        "BILI-CLIP": 180,
        "MIDFORM LEVERAGE": 360,
    }.get(asset, 90)


def settlement_status_label(status: str) -> str:
    normalized = str(status or "").strip().lower()
    return {
        "open": "OPEN",
        "won": "WIN",
        "flat": "FLAT",
        "stop-out": "STOP",
        "force-closed": "STOP",
        "closed": "MANUAL",
    }.get(normalized, normalized.upper() or "OPEN")


def settlement_tone(status: str) -> str:
    normalized = str(status or "").strip().lower()
    if normalized == "won":
        return "positive"
    if normalized in {"stop-out", "force-closed"}:
        return "negative"
    return "neutral"


def settlement_display_tone(status: str, fallback: str | None = None) -> str:
    tone = settlement_tone(status)
    if tone == "neutral" and fallback:
        return fallback
    return tone


def market_rule_treasury(treasury: dict[str, Any]) -> dict[str, Any]:
    return {
        "balance": 10**9,
        "disciplineRating": treasury.get("disciplineRating", 70),
    }


def position_settlement_multiplier(
    position: dict[str, Any],
    outcome: str,
    strategy_desk: dict[str, Any],
) -> float:
    risk_tier = str(ASSETS.get(position["asset"], {}).get("riskTier") or "medium")
    base = {
        "defensive": {"won": 1.14, "flat": 1.0, "stop-out": 0.74, "closed": 0.98},
        "low": {"won": 1.22, "flat": 0.99, "stop-out": 0.64, "closed": 0.96},
        "medium": {"won": 1.34, "flat": 0.97, "stop-out": 0.54, "closed": 0.93},
        "high": {"won": 1.52, "flat": 0.92, "stop-out": 0.42, "closed": 0.88},
    }.get(risk_tier, {"won": 1.3, "flat": 0.97, "stop-out": 0.55, "closed": 0.94}).get(outcome, 0.95)

    if outcome == "won":
        base += max(0, window_band_rank(strategy_desk.get("windowBand")) - 1) * 0.07
        base += max(0, confidence_rank(strategy_desk.get("confidence")) - 1) * 0.04
    elif outcome == "flat":
        base += 0.02 if confidence_rank(strategy_desk.get("confidence")) >= 2 else 0.0
    elif outcome == "stop-out":
        base += 0.04 if window_band_rank(strategy_desk.get("windowBand")) >= 1 else 0.0
    elif outcome == "closed":
        base += 0.02 if window_band_rank(strategy_desk.get("windowBand")) >= window_band_rank(position.get("entryWindowBand")) else -0.02
    return max(0.2, min(2.2, base))


def position_settlement_payout(
    position: dict[str, Any],
    outcome: str,
    strategy_desk: dict[str, Any],
) -> int:
    cost = int(position.get("cost", 0))
    multiplier = position_settlement_multiplier(position, outcome, strategy_desk)
    return max(0, int(round(cost * multiplier)))


def entry_window_label(position: dict[str, Any]) -> str:
    return str(
        position.get("entryWindowLabel")
        or position.get("entryWindowBandLabel")
        or position.get("horizon")
        or "-"
    )


def summarize_strategy_clause(text: str | None, *, limit: int = 34) -> str:
    return summarize_activity_text(str(text or "").strip(), limit=limit)


def build_position_thesis(
    position: dict[str, Any],
    strategy_desk: dict[str, Any],
    *,
    implied_outcome: str,
) -> str:
    asset = str(position.get("asset") or "仓位")
    current_window = str(
        strategy_desk.get("windowLabel")
        or strategy_desk.get("windowBandLabel")
        or strategy_desk.get("windowBand")
        or entry_window_label(position)
    )
    support = summarize_strategy_clause(
        strategy_desk.get("supportSummary") or position.get("entrySupportSummary"),
        limit=36,
    )

    if implied_outcome == "won":
        base = f"{asset} 仍吃得到 {current_window}"
    elif implied_outcome == "flat":
        base = f"{asset} 还留在 {current_window}，但优势一般"
    else:
        base = f"{asset} 的 {entry_window_label(position)} thesis 正在转弱"

    if support:
        return f"{base}，{support}。"
    return f"{base}。"


def build_position_invalidation(
    position: dict[str, Any],
    market: dict[str, Any],
    strategy_desk: dict[str, Any],
) -> str:
    entry_interrupt = int(position.get("entryInterruptRisk", market.get("interruptRisk", 0)))
    interrupt_threshold = max(46, min(78, entry_interrupt + 14))
    risk = summarize_strategy_clause(
        strategy_desk.get("riskSummary") or position.get("entryRiskSummary"),
        limit=32,
    )
    turn_open_count = int((market.get("signalSummary") or {}).get("turnOpenCount", 0))

    triggers: list[str] = []
    if risk:
        triggers.append(risk)
    if turn_open_count >= 1:
        triggers.append("再来一轮新指令插针")
    triggers.append(f"interrupt ≥ {interrupt_threshold}")
    return "若 " + " / ".join(dict.fromkeys(triggers))


def build_position_exit_plan(
    position: dict[str, Any],
    strategy_desk: dict[str, Any],
    *,
    implied_outcome: str,
    settle_now: bool,
    settle_outcome: str | None,
    remaining_sec: int,
    planned_hold_sec: int,
) -> str:
    if settle_now and settle_outcome == "stop-out":
        return "现在就该撤，不再继续留仓。"
    if settle_now and settle_outcome in {"won", "flat"}:
        return "这段窗口已经走满，可以按计划收口。"

    if implied_outcome == "won":
        if remaining_sec <= max(15, planned_hold_sec // 5):
            return f"再拿 {humanize_age(remaining_sec)} 后优先收米。"
        return f"窗口还剩 {humanize_age(remaining_sec)}，守住就等自动结算。"
    if implied_outcome == "flat":
        if remaining_sec <= max(20, planned_hold_sec // 4):
            return f"再观察 {humanize_age(remaining_sec)}，没扩散就平掉。"
        return "优势没有继续扩散，后半段随时准备收口。"
    if strategy_desk.get("windowBand") == "NOPE":
        return "窗口已经塌掉，按止损路线准备离场。"
    return "下一次风险抬头就撤，别硬扛回撤。"


def build_position_battle_report(
    position: dict[str, Any],
    outcome: str,
    reason: str,
    strategy_desk: dict[str, Any],
) -> str:
    asset = str(position.get("asset") or "仓位")
    entry_window = entry_window_label(position)
    support = summarize_strategy_clause(
        position.get("entrySupportSummary") or strategy_desk.get("supportSummary"),
        limit=34,
    )
    risk = summarize_strategy_clause(
        position.get("exitRiskSummary")
        or strategy_desk.get("riskSummary")
        or position.get("entryRiskSummary")
        or reason,
        limit=34,
    )

    if outcome == "won":
        detail = support or "盘面把整段窗口托住了"
        return f"{asset} 盈利兑现，{detail}，{entry_window} 走完整体 thesis。"
    if outcome == "flat":
        detail = support or "窗口没有继续扩散"
        return f"{asset} 平局离场，{detail}，先把仓位收回来。"
    if outcome == "stop-out":
        detail = risk or summarize_strategy_clause(reason, limit=34)
        return f"{asset} STOP，{detail}，原有 thesis 被打断。"
    raw_reason = str(reason or "").strip()
    if raw_reason.startswith("手动平仓:"):
        raw_reason = raw_reason.split(":", 1)[1].strip()
    detail = summarize_strategy_clause(raw_reason, limit=28)
    if detail:
        return f"{asset} 手动离场，在 {entry_window}内主动收口：{detail}。"
    return f"{asset} 手动离场，在 {entry_window}内主动收口。"


def evaluate_position_state(
    position: dict[str, Any],
    market: dict[str, Any],
    treasury: dict[str, Any],
    strategy_desk: dict[str, Any],
    now: datetime,
) -> dict[str, Any]:
    opened_at = parse_dt(str(position.get("openedAt") or isoformat_z(now)))
    age_sec = max(0, int((now - opened_at).total_seconds()))
    planned_hold_sec = max(
        15,
        int(
            position.get("plannedHoldSec")
            or min(asset_hold_cap_seconds(str(position.get("asset") or "")), int(strategy_desk.get("windowSecondsMax") or 90))
        ),
    )
    remaining_sec = max(0, planned_hold_sec - age_sec)

    entry_band_rank = window_band_rank(position.get("entryWindowBand"))
    current_band_rank = window_band_rank(strategy_desk.get("windowBand"))
    entry_seat_rank = seat_size_rank(position.get("entrySeatSize"))
    current_seat_rank = seat_size_rank(strategy_desk.get("seatSize"))
    entry_conf_rank = confidence_rank(position.get("entryConfidence"))
    current_conf_rank = confidence_rank(strategy_desk.get("confidence"))
    entry_interrupt = int(position.get("entryInterruptRisk", market.get("interruptRisk", 0)))
    entry_volatility = int(position.get("entryVolatility", market.get("volatility", 0)))
    interrupt = int(market.get("interruptRisk", 0))
    volatility = int(market.get("volatility", 0))
    signals = market.get("signalSummary", {})

    current_score = current_band_rank * 16 + current_seat_rank * 6 + current_conf_rank * 4 - interrupt * 0.18 - volatility * 0.08
    entry_score = entry_band_rank * 16 + entry_seat_rank * 6 + entry_conf_rank * 4 - entry_interrupt * 0.18 - entry_volatility * 0.08
    score_delta = round(current_score - entry_score, 1)

    allowed, market_reason = can_buy(position["asset"], market, market_rule_treasury(treasury))
    settle_now = False
    settle_outcome: str | None = None
    settle_reason = ""

    if market.get("regime") == "Risk-Off" or strategy_desk.get("windowBand") == "NOPE":
        settle_now = age_sec >= 10
        settle_outcome = "stop-out"
        settle_reason = "窗口塌到关盘，继续拿着不划算。"
    elif not allowed and market_reason != "鱼票余额不足":
        settle_now = age_sec >= 10
        settle_outcome = "stop-out"
        settle_reason = f"{market_reason}，仓位被动止损。"
    elif signals.get("turnOpenCount", 0) >= 2 and age_sec >= max(12, planned_hold_sec // 5):
        settle_now = True
        settle_outcome = "stop-out"
        settle_reason = "新指令同时插针，盘面太吵，先止损离场。"
    elif interrupt >= max(62, entry_interrupt + 18) and age_sec >= max(12, planned_hold_sec // 4):
        settle_now = True
        settle_outcome = "stop-out"
        settle_reason = "打断风险突然抬头，仓位扛着不划算。"
    elif age_sec >= planned_hold_sec:
        settle_now = True
        if current_band_rank >= max(1, entry_band_rank - 1) and current_conf_rank >= 1 and score_delta >= -8:
            if current_band_rank >= entry_band_rank or score_delta >= 3:
                settle_outcome = "won"
                settle_reason = "持有窗口走满，盘面没塌，按盈利结算。"
            else:
                settle_outcome = "flat"
                settle_reason = "窗口走完但优势没有继续扩散，按平局了结。"
        else:
            settle_outcome = "flat" if current_band_rank >= 1 else "stop-out"
            settle_reason = "持有期结束时优势不足，先把仓位收回来。"
    elif age_sec >= max(20, int(planned_hold_sec * 0.7)) and current_band_rank < entry_band_rank and score_delta <= -10:
        settle_now = True
        settle_outcome = "flat"
        settle_reason = "窗口走到后半段但没有走出来，按平局先结。"

    if settle_outcome:
        implied_outcome = settle_outcome
    elif current_band_rank >= entry_band_rank and current_conf_rank >= max(1, entry_conf_rank) and score_delta >= 4:
        implied_outcome = "won"
    elif current_band_rank >= 1 and score_delta >= -6:
        implied_outcome = "flat"
    else:
        implied_outcome = "stop-out"

    estimated_payout = position_settlement_payout(position, implied_outcome, strategy_desk)
    estimated_profit = estimated_payout - int(position.get("cost", 0))

    if settle_outcome == "stop-out" or implied_outcome == "stop-out":
        mark_label = "危险"
        mark_tone = "negative"
        mark_note = settle_reason or "盘面开始塌，最好准备撤。"
    elif remaining_sec <= max(15, planned_hold_sec // 5) and implied_outcome == "won":
        mark_label = "可收米"
        mark_tone = "positive"
        mark_note = "窗口快跑完了，可以考虑落袋。"
    elif implied_outcome == "won":
        mark_label = "浮盈中"
        mark_tone = "positive"
        mark_note = "当前盘面对这笔仓位还是友好的。"
    else:
        mark_label = "持有中"
        mark_tone = "neutral"
        mark_note = "仓位还在有效窗口内，先继续看盘。"

    pnl_label = f"{estimated_profit:+d} FT est"
    if implied_outcome == "flat":
        pnl_label = f"{estimated_profit:+d} FT est"

    thesis_text = build_position_thesis(position, strategy_desk, implied_outcome=implied_outcome)
    invalidation_text = build_position_invalidation(position, market, strategy_desk)
    exit_plan_text = build_position_exit_plan(
        position,
        strategy_desk,
        implied_outcome=implied_outcome,
        settle_now=settle_now,
        settle_outcome=settle_outcome,
        remaining_sec=remaining_sec,
        planned_hold_sec=planned_hold_sec,
    )

    return {
        "ageSec": age_sec,
        "plannedHoldSec": planned_hold_sec,
        "remainingSec": remaining_sec,
        "remainingLabel": humanize_age(remaining_sec),
        "estimatedPayout": estimated_payout,
        "estimatedProfitFt": estimated_profit,
        "displayStatusLabel": mark_label,
        "displayTone": mark_tone,
        "displayPnlLabel": pnl_label,
        "displayMeta": mark_note,
        "displayAux": f"剩余 {humanize_age(remaining_sec)}",
        "positionThesis": thesis_text,
        "positionInvalidation": invalidation_text,
        "positionExitPlan": exit_plan_text,
        "settleNow": settle_now,
        "settleOutcome": settle_outcome,
        "settleReason": settle_reason,
        "impliedOutcome": implied_outcome,
    }


def apply_position_settlement(
    position: dict[str, Any],
    treasury: dict[str, Any],
    *,
    outcome: str,
    reason: str,
    strategy_desk: dict[str, Any],
    now: datetime,
) -> tuple[int, int]:
    payout = position_settlement_payout(position, outcome, strategy_desk)
    profit = payout - int(position.get("cost", 0))
    treasury["balance"] += payout

    discipline_delta = {
        "won": 2,
        "flat": 0,
        "stop-out": -2,
        "closed": 1,
    }.get(outcome, 0)
    treasury["disciplineRating"] = max(0, min(100, treasury.get("disciplineRating", 70) + discipline_delta))

    status = outcome if outcome != "closed" else "closed"
    position["status"] = status
    position["closedAt"] = isoformat_z(now)
    position["reason"] = reason
    position["payout"] = payout
    position["profitFt"] = profit
    position["exitWindowBand"] = strategy_desk.get("windowBand")
    position["exitWindowLabel"] = strategy_desk.get("windowLabel")
    position["exitSeatSize"] = strategy_desk.get("seatSize")
    position["exitConfidence"] = strategy_desk.get("confidence")
    position["exitSupportSummary"] = strategy_desk.get("supportSummary")
    position["exitRiskSummary"] = strategy_desk.get("riskSummary")
    position["remainingSec"] = 0
    position["remainingLabel"] = "已结算"
    position["displayStatusLabel"] = settlement_status_label(status)
    position["displayTone"] = settlement_tone(status)
    position["displayPnlLabel"] = f"{profit:+d} FT"
    battle_report = build_position_battle_report(position, outcome, reason, strategy_desk)
    position["battleReport"] = battle_report
    position["displayMeta"] = battle_report
    position["displayAux"] = f"回收 {payout} FT"
    position["markToMarketOutcome"] = outcome
    position["positionThesis"] = None
    position["positionInvalidation"] = None
    position["positionExitPlan"] = None

    if outcome == "won":
        message = battle_report
        severity = "info"
    elif outcome == "flat":
        message = battle_report
        severity = "info"
    elif outcome == "stop-out":
        message = battle_report
        severity = "warn"
    else:
        message = battle_report
        severity = "info"

    append_event("position_settled", message, severity=severity)
    return payout, profit


def refresh_positions(
    positions: list[dict[str, Any]],
    market: dict[str, Any],
    treasury: dict[str, Any],
    strategy_desk: dict[str, Any],
    now: datetime,
) -> None:
    for position in positions:
        status = str(position.get("status") or "open").lower()
        if status == "force-closed":
            status = "stop-out"
            position["status"] = status

        if status == "open":
            state = evaluate_position_state(position, market, treasury, strategy_desk, now)
            position.update(
                {
                    "ageSec": state["ageSec"],
                    "plannedHoldSec": state["plannedHoldSec"],
                    "remainingSec": state["remainingSec"],
                    "remainingLabel": state["remainingLabel"],
                    "estimatedPayout": state["estimatedPayout"],
                    "estimatedProfitFt": state["estimatedProfitFt"],
                    "displayStatusLabel": state["displayStatusLabel"],
                    "displayTone": state["displayTone"],
                    "displayPnlLabel": state["displayPnlLabel"],
                    "displayMeta": state["displayMeta"],
                    "displayAux": state["displayAux"],
                    "positionThesis": state["positionThesis"],
                    "positionInvalidation": state["positionInvalidation"],
                    "positionExitPlan": state["positionExitPlan"],
                    "markToMarketOutcome": state["impliedOutcome"],
                }
            )
            if state["settleNow"] and state["settleOutcome"]:
                apply_position_settlement(
                    position,
                    treasury,
                    outcome=state["settleOutcome"],
                    reason=state["settleReason"],
                    strategy_desk=strategy_desk,
                    now=now,
                )
            continue

        payout = int(position.get("payout", 0))
        profit = int(position.get("profitFt", payout - int(position.get("cost", 0))))
        position["displayStatusLabel"] = settlement_status_label(status)
        position["displayTone"] = settlement_tone(status)
        position["displayPnlLabel"] = f"{profit:+d} FT"
        position["battleReport"] = str(position.get("battleReport") or position.get("reason") or "已结算")
        position["displayMeta"] = position["battleReport"]
        position["displayAux"] = f"回收 {payout} FT" if payout else "已结算"
        position["remainingSec"] = 0
        position["remainingLabel"] = "已结算"
        position["positionThesis"] = None
        position["positionInvalidation"] = None
        position["positionExitPlan"] = None


def position_hold_seconds(position: dict[str, Any]) -> int:
    opened_at = parse_dt(str(position.get("openedAt") or isoformat_z(utc_now())))
    closed_raw = position.get("closedAt") or position.get("updatedAt") or position.get("openedAt")
    closed_at = parse_dt(str(closed_raw or isoformat_z(utc_now())))
    return max(0, int((closed_at - opened_at).total_seconds()))


def settled_positions_desc(positions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        (position for position in positions if str(position.get("status") or "").lower() != "open"),
        key=lambda position: parse_dt(str(position.get("closedAt") or position.get("openedAt") or isoformat_z(utc_now()))),
        reverse=True,
    )


def shorten_battle_report(position: dict[str, Any], *, limit: int = 48) -> str:
    report = str(position.get("battleReport") or position.get("displayMeta") or position.get("reason") or "已结算").strip()
    asset = str(position.get("asset") or "").strip()
    if asset and report.startswith(asset):
        report = report[len(asset) :].lstrip(" ，,:：")
    report = report.replace(" 内主动收口", "内主动收口")
    return summarize_activity_text(report, limit=limit)


def build_trade_blotter(positions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for position in settled_positions_desc(positions):
        hold_seconds = position_hold_seconds(position)
        status = str(position.get("status") or "closed").lower()
        rows.append(
            {
                "id": position.get("id"),
                "asset": str(position.get("asset") or "仓位"),
                "status": status,
                "displayStatusLabel": str(position.get("displayStatusLabel") or settlement_status_label(status)),
                "displayTone": str(position.get("displayTone") or settlement_display_tone(status)),
                "pnlLabel": str(position.get("displayPnlLabel") or f"{int(position.get('profitFt', 0)):+d} FT"),
                "holdLabel": humanize_age(hold_seconds),
                "closedAt": position.get("closedAt"),
                "battleReport": str(position.get("battleReport") or position.get("displayMeta") or position.get("reason") or "已结算").replace(" 内主动收口", "内主动收口"),
                "battleReportShort": shorten_battle_report(position),
                "entryWindowLabel": entry_window_label(position),
                "style": str(position.get("style") or "maker"),
            }
        )
    return rows


def discipline_delta_for_position(position: dict[str, Any]) -> int:
    status = str(position.get("status") or "").strip().lower()
    delta = {
        "won": 2,
        "flat": 1,
        "closed": 1,
        "stop-out": -2,
        "force-closed": -2,
    }.get(status, 0)

    if str(position.get("entryRegime") or "").strip() == "Risk-Off":
        delta -= 1

    planned_hold = max(0, int(position.get("plannedHoldSec") or 0))
    hold_seconds = position_hold_seconds(position)
    if status in {"won", "flat", "closed"} and planned_hold and hold_seconds <= planned_hold:
        delta += 1
    return delta


def build_discipline_headline(
    *,
    score: int,
    wins: int,
    flats: int,
    stops: int,
    manuals: int,
    settled_count: int,
) -> str:
    if settled_count <= 0:
        return "账本尚未成交，纪律曲线还没开板。"
    if stops >= max(2, wins + 1):
        return "止损单偏多，attention 不适合硬上杠杆。"
    if manuals >= max(2, wins):
        return "主动收口占优，像个在做 attention market making 的人。"
    if wins > max(flats, stops):
        return "盈利单领先，短窗执行开始像样了。"
    if flats >= max(wins, stops):
        return "平推单较多，说明你在尊重波动而不是乱追价。"
    if score >= 78:
        return "纪律曲线抬头，盘面允许你继续一本正经地胡来。"
    return "纪律仍在中性区，轻仓继续比乱冲更值钱。"


def build_discipline_snapshot(positions: list[dict[str, Any]], treasury: dict[str, Any]) -> dict[str, Any]:
    settled = settled_positions_desc(positions)
    wins = sum(1 for position in settled if str(position.get("status") or "").lower() == "won")
    flats = sum(1 for position in settled if str(position.get("status") or "").lower() == "flat")
    stops = sum(1 for position in settled if str(position.get("status") or "").lower() in {"stop-out", "force-closed"})
    manuals = sum(1 for position in settled if str(position.get("status") or "").lower() == "closed")

    score = 70
    sparkline: list[int] = []
    for position in reversed(settled[:8]):
        score = max(0, min(100, score + discipline_delta_for_position(position)))
        sparkline.append(score)

    if not sparkline:
        score = max(0, min(100, int(treasury.get("disciplineRating", 70))))
        sparkline = [score]

    hold_values = [position_hold_seconds(position) for position in settled]
    avg_hold_label = humanize_age(round(sum(hold_values) / len(hold_values))) if hold_values else "-"
    return {
        "score": int(score),
        "wins": wins,
        "flats": flats,
        "stops": stops,
        "manuals": manuals,
        "avgHoldLabel": avg_hold_label,
        "sparkline": sparkline,
        "headline": build_discipline_headline(
            score=int(score),
            wins=wins,
            flats=flats,
            stops=stops,
            manuals=manuals,
            settled_count=len(settled),
        ),
    }


def build_session_recap(
    positions: list[dict[str, Any]],
    discipline: dict[str, Any],
) -> dict[str, str]:
    settled = settled_positions_desc(positions)
    if not settled:
        return {
            "headline": "本轮还没成交，attention book 仍是空仓。",
            "subline": "先等第一笔 fill 再谈纪律。",
        }

    wins = int(discipline.get("wins", 0))
    flats = int(discipline.get("flats", 0))
    stops = int(discipline.get("stops", 0))
    manuals = int(discipline.get("manuals", 0))
    total = len(settled)

    if manuals >= max(2, wins):
        subline = "alpha 主要来自主动收口，看起来比老板想象得更专业。"
    elif wins > max(flats, stops):
        subline = "盈利主要来自等回包时的轻仓拿捏，不像乱刷，更像做市。"
    elif stops >= max(2, wins + 1):
        subline = "插针偏多，说明盘面太吵，别把注意力当高贝塔尾仓。"
    elif flats >= max(wins, stops):
        subline = "多数仓位是防守平推，说明你至少没有把摸鱼做成追涨杀跌。"
    elif int(discipline.get("score", 70)) >= 80:
        subline = "你不是在摸鱼，你在管理一条带点 alpha 的纪律曲线。"
    else:
        subline = "attention inventory 还算平稳，继续按轻仓终端来玩。"

    return {
        "headline": f"本轮共 {total} 笔，{wins}W / {flats}F / {stops}S。",
        "subline": subline,
    }


def recalculate_state(write_back: bool = True) -> dict[str, Any]:
    session = read_json(session_path(), default_session())
    settings = load_settings()
    now = utc_now()
    events = load_events()
    previous_thread_markets = session.get("threadMarkets", [])
    previous_strategy_desk = session.get("strategyDesk", {})
    previous_monitor = session.get("codexMonitor", {})
    shock = recent_market_shock(events)
    all_agents = session.get("agents", [])
    market_agents = market_scope_agents(session, settings)
    visible_agents = dashboard_agents(session, settings)

    running_cards: list[dict[str, Any]] = []
    for agent in market_agents:
        started = parse_dt(agent["startedAt"])
        uptime_sec = max(0, int((now - started).total_seconds()))
        role = agent.get("role", "default")
        lifecycle = agent.get("lifecycle", "running")
        stage = stage_for_agent(agent, uptime_sec)
        base = ROLE_BASE.get(role, ROLE_BASE["default"])
        mult = STAGE_MULTIPLIERS[stage]
        liquidity = round(base["liquidity"] * mult["liquidity"])
        volatility = round(base["volatility"] * mult["volatility"])
        interrupt = round(base["interrupt"] * mult["interrupt"])
        activity_liq, activity_vol, activity_interrupt = agent_activity_adjustment(agent)
        liquidity = clamp_market_score(liquidity + activity_liq)
        volatility = clamp_market_score(volatility + activity_vol)
        interrupt = clamp_market_score(interrupt + activity_interrupt)
        agent["uptimeSec"] = uptime_sec
        agent["stage"] = stage
        agent["inferredAction"] = inferred_action(role, stage, lifecycle)
        agent["liquidityScore"] = liquidity
        agent["volatilityScore"] = volatility
        agent["interruptScore"] = interrupt
        agent["confidence"] = "medium" if stage in {"warming", "late"} else "high"
        running_cards.append(agent)

    thread_markets = build_thread_markets(session, settings)
    market = session.get("market", {})
    previous_regime = market.get("regime", "Risk-Off")
    market.update(market_snapshot_from_state(running_cards, thread_markets, shock=shock))

    treasury = session.get("treasury", default_session()["treasury"])
    accrue_balance(treasury, market["mintRate"], now)
    treasury["balance"] = max(0, treasury["balance"])
    treasury["disciplineRating"] = max(0, min(100, treasury.get("disciplineRating", 70)))
    market["orderBook"] = make_order_book(market, treasury)

    positions = session.get("positions", [])
    pre_settlement_desk = build_strategy_desk(market, treasury, positions, thread_markets)
    refresh_positions(positions, market, treasury, pre_settlement_desk, now)
    market["orderBook"] = make_order_book(market, treasury)

    if previous_regime != market["regime"]:
        append_event("regime_changed", f"市场相位切换为 {market['regime']}", severity="info")

    next_strategy_desk = build_strategy_desk(market, treasury, positions, thread_markets)
    next_codex_monitor = build_codex_monitor_summary(session, settings, thread_markets=thread_markets)
    blotter = build_trade_blotter(positions)
    discipline = build_discipline_snapshot(positions, treasury)
    session_recap = build_session_recap(positions, discipline)
    emit_market_tape_events(
        previous_thread_markets if isinstance(previous_thread_markets, list) else [],
        thread_markets,
        previous_strategy_desk if isinstance(previous_strategy_desk, dict) else {},
        next_strategy_desk,
        previous_monitor if isinstance(previous_monitor, dict) else {},
        next_codex_monitor,
    )

    session["session"]["updatedAt"] = isoformat_z(now)
    session["market"] = market
    session["treasury"] = treasury
    session["strategyDesk"] = next_strategy_desk
    session["blotter"] = blotter
    session["discipline"] = discipline
    session["sessionRecap"] = session_recap
    session["feed"] = load_events(limit=20)
    session["positions"] = positions
    session["visibleAgents"] = visible_agents
    agent_groups = build_agent_groups(session, settings, thread_markets=thread_markets)
    session["threadMarkets"] = thread_markets
    session["agentGroups"] = agent_groups
    session["activeAgents"] = build_active_agents(agent_groups)
    session["codexMonitor"] = next_codex_monitor

    if write_back:
        write_json(session_path(), session)
        write_json(portfolio_path(), treasury)
        write_json(agents_path(), {"agents": all_agents, "updatedAt": session["session"]["updatedAt"]})
        write_json(latest_snapshot_path(), {"market": market, "treasury": treasury, "updatedAt": session["session"]["updatedAt"]})
    return session


def ensure_initialized(demo: bool = False) -> dict[str, Any]:
    STATE_ROOT.mkdir(parents=True, exist_ok=True)
    EVENTS_ROOT.mkdir(parents=True, exist_ok=True)
    SNAPSHOTS_ROOT.mkdir(parents=True, exist_ok=True)
    LOGS_ROOT.mkdir(parents=True, exist_ok=True)
    if not settings_path().exists():
        save_settings(default_settings())
    if not session_path().exists():
        session = default_session()
        if demo:
            seed_demo(session)
        write_json(session_path(), session)
        append_event("session_init", "Fish Exchange 账本已初始化。")
    session = recalculate_state(write_back=True)
    return session


def seed_demo(session: dict[str, Any]) -> None:
    now = utc_now()
    session["agents"] = [
        {
            "id": "agent-001",
            "name": "Explorer A",
            "role": "explorer",
            "lifecycle": "running",
            "startedAt": isoformat_z(now - timedelta(minutes=3)),
            "updatedAt": isoformat_z(now),
            "lastEvent": "演示 explorer 已接入",
        },
        {
            "id": "agent-002",
            "name": "Worker B",
            "role": "worker",
            "lifecycle": "running",
            "startedAt": isoformat_z(now - timedelta(minutes=9)),
            "updatedAt": isoformat_z(now),
            "lastEvent": "演示 worker 已接入",
        },
    ]
    session["positions"] = []
    session["treasury"]["balance"] = 72
    session["treasury"]["mintedToday"] = 72
    session["treasury"]["spentToday"] = 0


def next_id(prefix: str, existing_ids: list[str]) -> str:
    index = 1
    while True:
        candidate = f"{prefix}-{index:03d}"
        if candidate not in existing_ids:
            return candidate
        index += 1


def upsert_agent(
    session: dict[str, Any],
    *,
    agent_id: str | None = None,
    external_id: str | None = None,
    source: str | None = None,
    name: str | None = None,
    role: str | None = None,
    lifecycle: str | None = None,
    started_at: datetime | None = None,
    note: str | None = None,
    parent_thread_id: str | None = None,
    extra_fields: dict[str, Any] | None = None,
    now: datetime | None = None,
    create_if_missing: bool = True,
) -> tuple[dict[str, Any], bool]:
    now = now or utc_now()
    existing_ids = [agent["id"] for agent in session.get("agents", [])]
    existing = resolve_agent(session, agent_id=agent_id, external_id=external_id)
    if existing:
        if name:
            existing["name"] = name
        if role:
            existing["role"] = role
        if lifecycle:
            existing["lifecycle"] = lifecycle
        if source:
            existing["source"] = source
        if external_id:
            existing["externalId"] = external_id
        if started_at:
            existing["startedAt"] = isoformat_z(started_at)
        if note is not None:
            existing["lastEvent"] = note
        if parent_thread_id is not None:
            existing["parentThreadId"] = parent_thread_id
        if extra_fields:
            existing.update(extra_fields)
        existing["updatedAt"] = isoformat_z(now)
        return existing, False

    if not create_if_missing:
        lookup = agent_id or external_id or "unknown"
        raise ValueError(f"Unknown agent: {lookup}")
    if not name:
        raise ValueError("Name is required when creating a new agent.")

    agent = {
        "id": agent_id or next_id("agent", existing_ids),
        "externalId": external_id,
        "source": source or DEFAULT_SOURCE,
        "name": name,
        "role": role or "default",
        "lifecycle": lifecycle or "running",
        "startedAt": isoformat_z(started_at or now),
        "updatedAt": isoformat_z(now),
        "lastEvent": note or "刚接入交易大厅",
        "parentThreadId": parent_thread_id,
    }
    if extra_fields:
        agent.update(extra_fields)
    session.setdefault("agents", []).append(agent)
    return agent, True


def cmd_init(args: argparse.Namespace) -> int:
    session = ensure_initialized(demo=args.demo)
    print(f"Initialized Fish Exchange at {STATE_ROOT}")
    print(f"Regime: {session['market']['regime']}")
    return 0


def cmd_add_agent(args: argparse.Namespace) -> int:
    ensure_initialized()
    session = read_json(session_path(), default_session())
    now = utc_now()
    started_at = parse_dt(args.started_at) if args.started_at else now
    agent, created = upsert_agent(
        session,
        agent_id=args.id,
        external_id=args.external_id,
        source=args.source,
        name=args.name,
        role=args.role,
        lifecycle=args.lifecycle,
        started_at=started_at,
        note=args.note or ("刚接入交易大厅" if args.source != "codex" else "由 spawn_agent 接入 Fish Exchange"),
        now=now,
        create_if_missing=True,
    )
    agent_id = agent["id"]
    if created:
        event_message = f"{agent['name']} ({agent['role']}) 已接入市场。"
        event_type = "agent_started"
    else:
        event_message = f"{agent['name']} 已完成 upsert 同步。"
        event_type = "agent_updated"
    write_json(session_path(), session)
    append_event(event_type, event_message)
    recalculate_state(write_back=True)
    print(f"Added agent {agent_id}")
    return 0


def find_agent(session: dict[str, Any], agent_id: str | None = None, external_id: str | None = None) -> dict[str, Any]:
    agent = resolve_agent(session, agent_id=agent_id, external_id=external_id)
    if agent is not None:
        return agent
    if agent_id:
        raise SystemExit(f"Unknown agent id: {agent_id}")
    raise SystemExit(f"Unknown external agent id: {external_id}")


def cmd_set_agent(args: argparse.Namespace) -> int:
    ensure_initialized()
    require_agent_lookup(args.id, args.external_id)
    session = read_json(session_path(), default_session())
    agent, _ = upsert_agent(
        session,
        agent_id=args.id,
        external_id=args.external_id,
        source=args.source,
        name=args.name,
        role=args.role,
        lifecycle=args.lifecycle,
        started_at=parse_dt(args.started_at) if args.started_at else None,
        note=args.note or "状态已更新",
        now=utc_now(),
        create_if_missing=False,
    )
    write_json(session_path(), session)
    append_event("agent_updated", f"{agent['name']} 已更新为 {agent['lifecycle']}。")
    recalculate_state(write_back=True)
    print(f"Updated {agent['id']}")
    return 0


def cmd_complete_agent(args: argparse.Namespace) -> int:
    ensure_initialized()
    require_agent_lookup(args.id, args.external_id)
    session = read_json(session_path(), default_session())
    agent = find_agent(session, agent_id=args.id, external_id=args.external_id)
    agent["lifecycle"] = "done"
    agent["updatedAt"] = isoformat_z(utc_now())
    agent["lastEvent"] = "已回包"
    write_json(session_path(), session)
    append_event("agent_completed", f"{agent['name']} 已回包。", severity="info")
    recalculate_state(write_back=True)
    print(f"Completed {agent['id']}")
    return 0


def cmd_list_agents(args: argparse.Namespace) -> int:
    session = recalculate_state(write_back=True)
    for agent in session["agents"]:
        print(
            f"{agent['id']}  {agent['name']}  role={agent['role']}  "
            f"lifecycle={agent['lifecycle']} stage={agent.get('stage','-')} uptime={agent.get('uptimeSec',0)}s"
        )
    return 0


def cmd_open_position(args: argparse.Namespace) -> int:
    try:
        position_id, _ = open_position_transaction(args.asset, args.style, reason="manual open")
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    print(f"Opened {position_id}")
    return 0


def find_position(session: dict[str, Any], position_id: str) -> dict[str, Any]:
    for position in session["positions"]:
        if position["id"] == position_id:
            return position
    raise SystemExit(f"Unknown position id: {position_id}")


def open_position_transaction(asset: str, style: str, reason: str = "manual open") -> tuple[str, dict[str, Any]]:
    ensure_initialized()
    session = recalculate_state(write_back=True)
    if asset not in ASSETS:
        raise ValueError(f"Unknown asset: {asset}")
    allowed, denial_reason = can_buy(asset, session["market"], session["treasury"])
    if not allowed:
        raise ValueError(f"Cannot open {asset}: {denial_reason}")
    existing_ids = [position["id"] for position in session["positions"]]
    position_id = next_id("pos", existing_ids)
    cost = ASSETS[asset]["cost"]
    strategy_desk = session.get("strategyDesk", {})
    planned_hold_sec = max(
        15,
        min(
            asset_hold_cap_seconds(asset),
            int(strategy_desk.get("windowSecondsMax") or asset_hold_cap_seconds(asset)),
        ),
    )
    opened_at = utc_now()
    session["treasury"]["balance"] -= cost
    session["treasury"]["spentToday"] += cost
    session["positions"].append(
        {
            "id": position_id,
            "asset": asset,
            "style": style,
            "status": "open",
            "openedAt": isoformat_z(opened_at),
            "cost": cost,
            "horizon": ASSETS[asset]["horizon"],
            "reason": reason,
            "entryWindowBand": strategy_desk.get("windowBand"),
            "entryWindowBandLabel": strategy_desk.get("windowBandLabel"),
            "entryWindowLabel": strategy_desk.get("windowLabel"),
            "entrySeatSize": strategy_desk.get("seatSize"),
            "entrySeatLabel": strategy_desk.get("seatLabel"),
            "entryConfidence": strategy_desk.get("confidence"),
            "entryConfidenceLabel": strategy_desk.get("confidenceLabel"),
            "entryLiquidity": session["market"].get("liquidity"),
            "entryVolatility": session["market"].get("volatility"),
            "entryInterruptRisk": session["market"].get("interruptRisk"),
            "entryRegime": session["market"].get("regime"),
            "entryHeadline": strategy_desk.get("headline"),
            "entrySupportSummary": strategy_desk.get("supportSummary"),
            "entryRiskSummary": strategy_desk.get("riskSummary"),
            "plannedHoldSec": planned_hold_sec,
            "plannedExitAt": isoformat_z(opened_at + timedelta(seconds=planned_hold_sec)),
        }
    )
    write_json(session_path(), session)
    append_event(
        "position_opened",
        f"已开仓 {asset}，风格 {style}，目标窗口 {strategy_desk.get('windowLabel', ASSETS[asset]['horizon'])}。",
    )
    return position_id, recalculate_state(write_back=True)


def close_position_transaction(position_id: str, reason: str = "manual") -> dict[str, Any]:
    ensure_initialized()
    session = recalculate_state(write_back=True)
    position = find_position(session, position_id)
    if position["status"] != "open":
        raise ValueError(f"Position {position_id} is not open.")
    apply_position_settlement(
        position,
        session["treasury"],
        outcome="closed",
        reason=f"手动平仓: {reason}",
        strategy_desk=session.get("strategyDesk", {}),
        now=utc_now(),
    )
    write_json(session_path(), session)
    return recalculate_state(write_back=True)


def cmd_close_position(args: argparse.Namespace) -> int:
    try:
        close_position_transaction(args.id, args.reason)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    print(f"Closed {args.id}")
    return 0


def cmd_snapshot(args: argparse.Namespace) -> int:
    session = recalculate_state(write_back=True)
    payload = {
        "market": session["market"],
        "treasury": session["treasury"],
        "agents": session["agents"],
        "positions": session["positions"],
        "blotter": session.get("blotter", []),
        "discipline": session.get("discipline", {}),
        "sessionRecap": session.get("sessionRecap", {}),
        "strategyDesk": session["strategyDesk"],
        "feed": session["feed"],
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    session = recalculate_state(write_back=True)
    market = session["market"]
    treasury = session["treasury"]
    desk = session["strategyDesk"]
    print("Fish Exchange Market Brief")
    print(f"Regime: {market['regime']}")
    print(
        f"Liquidity={market['liquidity']}  Volatility={market['volatility']}  "
        f"Interrupt Risk={market['interruptRisk']}  Mint Rate={market['mintRate']}"
    )
    print(f"Fish Tickets={treasury['balance']}  Discipline={treasury['disciplineRating']}")
    print(f"Call: {market['marketCall']}")
    print(f"Desk: {desk['headline']}")
    print(
        f"Window={desk.get('windowBand', '-')} {desk.get('windowBandLabel', '')}  "
        f"Duration={desk.get('windowLabel', '-')}  Seat={desk.get('seatLabel', '-')}  "
        f"Confidence={desk.get('confidenceLabel', '-')}"
    )
    print("Top Suggestions:")
    for item in desk["suggestions"]:
        print(f"- {item['asset']} [{item['style']}] cost={item['cost']} horizon={item['horizon']} :: {item['rationale']}")
    return 0


def cmd_codex_start(args: argparse.Namespace) -> int:
    namespace = argparse.Namespace(
        id=None,
        external_id=args.external_id,
        source="codex",
        name=args.name,
        role=args.role,
        lifecycle="running",
        started_at=args.started_at,
        note=args.note or "由 spawn_agent 接入 Fish Exchange",
    )
    return cmd_add_agent(namespace)


def cmd_codex_wait(args: argparse.Namespace) -> int:
    namespace = argparse.Namespace(
        id=None,
        external_id=args.external_id,
        name=None,
        role=None,
        lifecycle="waiting",
        source="codex",
        started_at=None,
        note=args.note or "等待 wait_agent / send_input",
    )
    return cmd_set_agent(namespace)


def cmd_codex_done(args: argparse.Namespace) -> int:
    namespace = argparse.Namespace(
        id=None,
        external_id=args.external_id,
    )
    return cmd_complete_agent(namespace)


def load_sync_agents(args: argparse.Namespace) -> list[dict[str, Any]]:
    if getattr(args, "from_thread", None):
        return load_thread_payload_agents(
            thread_selector=args.from_thread,
            include_closed=getattr(args, "include_closed", False),
            state_db=Path(getattr(args, "state_db", "")) if getattr(args, "state_db", None) else None,
        )["agents"]
    if args.file:
        raw = Path(args.file).read_text(encoding="utf-8")
    else:
        raw = sys.stdin.read()
    if not raw.strip():
        raise SystemExit("No JSON payload provided for codex-sync.")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SystemExit(f"Invalid JSON payload: {exc}") from exc
    if isinstance(payload, dict):
        agents = payload.get("agents")
    else:
        agents = payload
    if not isinstance(agents, list):
        raise SystemExit("codex-sync expects a JSON array or an object with an 'agents' array.")
    normalized: list[dict[str, Any]] = []
    for index, item in enumerate(agents, start=1):
        if not isinstance(item, dict):
            raise SystemExit(f"Agent entry #{index} must be an object.")
        external_id = item.get("externalId") or item.get("external_id")
        if not external_id:
            raise SystemExit(f"Agent entry #{index} is missing externalId.")
        normalized.append(
            {
                "externalId": str(external_id),
                "name": item.get("name"),
                "role": item.get("role"),
                "lifecycle": item.get("lifecycle"),
                "startedAt": item.get("startedAt") or item.get("started_at"),
                "updatedAt": item.get("updatedAt") or item.get("updated_at"),
                "lastCodexActivityAt": item.get("lastCodexActivityAt"),
                "note": item.get("note") or item.get("lastEvent"),
                "parentThreadId": item.get("parentThreadId"),
                "edgeStatus": item.get("edgeStatus"),
                "activityBand": item.get("activityBand"),
                "secondsSinceUpdate": item.get("secondsSinceUpdate"),
                "lifecycleSource": item.get("lifecycleSource"),
                "signalConfidence": item.get("signalConfidence"),
                "statusReason": item.get("statusReason"),
                "activityLabel": item.get("activityLabel"),
                "headline": item.get("headline"),
                "activityKind": item.get("activityKind"),
                "lastUserMessage": item.get("lastUserMessage"),
                "lastAgentMessage": item.get("lastAgentMessage"),
            }
        )
    return normalized


def codex_state_db_path(custom: Path | None = None) -> Path:
    return custom or (CODEX_HOME / "state_5.sqlite")


def latest_thread_id_from_index() -> str:
    index_path = CODEX_HOME / "session_index.jsonl"
    if not index_path.exists():
        raise SystemExit(f"Session index not found: {index_path}")
    latest_id: str | None = None
    with index_path.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
            thread_id = payload.get("id")
            if thread_id:
                latest_id = str(thread_id)
    if not latest_id:
        raise SystemExit("Could not determine latest thread id from session_index.jsonl")
    return latest_id


def session_index_path() -> Path:
    return CODEX_HOME / "session_index.jsonl"


def load_session_thread_name_index() -> dict[str, dict[str, str]]:
    index_path = session_index_path()
    if not index_path.exists():
        return {}

    stat = index_path.stat()
    stamp = (stat.st_mtime_ns, stat.st_size)
    cached_stamp = SESSION_INDEX_CACHE.get("stamp")
    cached_index = SESSION_INDEX_CACHE.get("index")
    if cached_stamp == stamp and isinstance(cached_index, dict):
        return cached_index

    thread_names: dict[str, dict[str, str]] = {}
    with index_path.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue

            thread_id = str(payload.get("id") or "").strip()
            if not thread_id:
                continue

            thread_name = compress_whitespace(str(payload.get("thread_name") or "").strip())
            updated_at = str(payload.get("updated_at") or "").strip()
            if not thread_name:
                continue

            thread_names[thread_id] = {
                "threadName": thread_name,
                "updatedAt": updated_at,
            }

    SESSION_INDEX_CACHE["stamp"] = stamp
    SESSION_INDEX_CACHE["index"] = thread_names
    return thread_names


def thread_summary(thread_selector: str | None, state_db: Path | None = None) -> dict[str, str]:
    payload = load_thread_payload_agents(
        thread_selector=thread_selector,
        include_closed=False,
        state_db=state_db,
    )
    return {
        "threadId": payload["threadId"],
        "threadTitle": payload["threadTitle"],
    }


def resolve_thread_title(
    thread_id: str,
    title: str,
    *,
    thread_name_index: dict[str, dict[str, str]] | None = None,
    fallback: str | None = None,
) -> str:
    index = thread_name_index if thread_name_index is not None else load_session_thread_name_index()
    renamed = compress_whitespace(str(index.get(thread_id, {}).get("threadName") or "").strip())
    source = renamed or str(title or "")
    return summarize_thread_title(source, fallback=fallback or thread_id)


def load_thread_metadata(thread_ids: list[str], state_db: Path | None = None) -> dict[str, dict[str, Any]]:
    normalized = normalize_thread_ids(thread_ids)
    if not normalized:
        return {}
    db_path = codex_state_db_path(state_db)
    if not db_path.exists():
        return {}

    placeholders = ",".join("?" for _ in normalized)
    connection = sqlite3.connect(str(db_path))
    connection.row_factory = sqlite3.Row
    try:
        rows = connection.execute(
            f"select id, title, first_user_message, updated_at, rollout_path from threads where id in ({placeholders})",
            normalized,
        ).fetchall()
    finally:
        connection.close()

    thread_name_index = load_session_thread_name_index()
    metadata: dict[str, dict[str, Any]] = {}
    for row in rows:
        activity = rollout_activity_snapshot(row["rollout_path"])
        metadata[str(row["id"])] = {
            "threadId": str(row["id"]),
            "threadTitle": resolve_thread_title(
                str(row["id"]),
                str(row["title"]),
                thread_name_index=thread_name_index,
                fallback=str(row["id"]),
            ),
            "updatedAt": activity.get("lastActivityAt") or isoformat_z(parse_epochish(row["updated_at"])),
            "activityLabel": activity.get("activityLabel"),
            "headline": activity.get("headline"),
            "rolloutStatusReason": activity.get("statusReason"),
            "lifecycleHint": activity.get("lifecycleHint"),
            "activityKind": activity.get("activityKind"),
            "signalConfidence": activity.get("signalConfidence"),
        }
    return metadata


def search_parent_threads(
    query: str | None = None,
    *,
    limit: int = THREAD_FINDER_DEFAULT_LIMIT,
    state_db: Path | None = None,
) -> list[dict[str, Any]]:
    db_path = codex_state_db_path(state_db)
    if not db_path.exists():
        return []

    normalized_query = compress_whitespace(query or "").lower()
    thread_name_index = load_session_thread_name_index()
    matched_name_ids = [
        thread_id
        for thread_id, info in thread_name_index.items()
        if normalized_query
        and (
            normalized_query in thread_id.lower()
            or normalized_query in compress_whitespace(str(info.get("threadName") or "")).lower()
        )
    ]
    connection = sqlite3.connect(str(db_path))
    connection.row_factory = sqlite3.Row
    try:
        sql = """
            select
              t.id,
              t.title,
              t.first_user_message,
              t.updated_at
            from threads t
            where t.archived = 0
              and t.source != 'exec'
              and not exists (
                select 1
                from thread_spawn_edges e
                where e.child_thread_id = t.id
              )
        """
        params: list[Any] = []
        if normalized_query:
            needle = f"%{normalized_query}%"
            conditions = [
                "lower(t.id) like ?",
                "lower(t.title) like ?",
                "lower(coalesce(t.first_user_message, '')) like ?",
            ]
            params.extend([needle, needle, needle])
            if matched_name_ids:
                name_placeholders = ",".join("?" for _ in matched_name_ids)
                conditions.append(f"t.id in ({name_placeholders})")
                params.extend(matched_name_ids)
            sql += "\n              and (\n                " + "\n                or ".join(conditions) + "\n              )\n"
        sql += """
            order by t.updated_at desc, t.created_at desc
            limit ?
        """
        params.append(max(1, min(int(limit), THREAD_FINDER_SEARCH_LIMIT)))
        rows = connection.execute(sql, params).fetchall()
    finally:
        connection.close()

    return [
        {
            "threadId": str(row["id"]),
            "threadTitle": resolve_thread_title(
                str(row["id"]),
                str(row["title"]),
                thread_name_index=thread_name_index,
                fallback=str(row["id"]),
            ),
            "updatedAt": isoformat_z(parse_epochish(row["updated_at"])),
        }
        for row in rows
    ]


def list_recent_parent_threads(limit: int = THREAD_FINDER_DEFAULT_LIMIT, state_db: Path | None = None) -> list[dict[str, Any]]:
    return search_parent_threads(limit=limit, state_db=state_db)


def resolve_thread_selector(thread_selector: str | None) -> str:
    selector = (thread_selector or "current").strip()
    if selector == "current":
        env_id = os.environ.get("CODEX_THREAD_ID")
        if env_id:
            return env_id
        return latest_thread_id_from_index()
    if selector == "latest":
        return latest_thread_id_from_index()
    return selector


def preferred_thread_selector() -> str:
    settings = load_settings()
    selected_thread_id = selected_watch_thread_id(settings)
    return selected_thread_id or "current"


def bind_thread(thread_id: str, thread_title: str) -> None:
    settings = load_settings()
    watch_ids = normalize_thread_ids([thread_id, *settings.get("watchThreadIds", [])])
    settings["watchThreadIds"] = watch_ids
    settings["selectedThreadId"] = thread_id
    settings["boundThreadId"] = thread_id
    settings["boundThreadTitle"] = thread_title
    settings["boundThreadBoundAt"] = isoformat_z(utc_now())
    save_settings(settings)


def watch_thread(thread_selector: str | None, *, select: bool = True, state_db: Path | None = None) -> dict[str, str]:
    summary = thread_summary(thread_selector, state_db=state_db)
    settings = load_settings()
    settings["watchThreadIds"] = normalize_thread_ids([summary["threadId"], *settings.get("watchThreadIds", [])])
    if select:
        settings["selectedThreadId"] = summary["threadId"]
        settings["boundThreadTitle"] = summary["threadTitle"]
        settings["boundThreadBoundAt"] = isoformat_z(utc_now())
    save_settings(settings)
    return summary


def unwatch_thread(thread_id: str, *, state_db: Path | None = None) -> dict[str, Any]:
    settings = load_settings()
    watch_ids = [value for value in normalize_thread_ids(settings.get("watchThreadIds")) if value != thread_id]
    settings["watchThreadIds"] = watch_ids
    metadata = load_thread_metadata(watch_ids, state_db=state_db) if watch_ids else {}
    settings = reconcile_watch_settings(settings, metadata=metadata, now=utc_now())
    save_settings(settings)
    return {
        "watchThreadIds": normalize_thread_ids(settings.get("watchThreadIds")),
        "selectedThreadId": selected_watch_thread_id(settings),
    }


def select_watch_thread(thread_id: str, *, state_db: Path | None = None) -> dict[str, Any]:
    settings = load_settings()
    watch_ids = normalize_thread_ids(settings.get("watchThreadIds"))
    if thread_id not in watch_ids:
        raise SystemExit(f"Thread is not in watchlist: {thread_id}")
    settings["selectedThreadId"] = thread_id
    metadata = load_thread_metadata([thread_id], state_db=state_db)
    settings = reconcile_watch_settings(settings, metadata=metadata, now=utc_now())
    save_settings(settings)
    return {
        "watchThreadIds": watch_ids,
        "selectedThreadId": thread_id,
        "selectedThreadTitle": metadata.get(thread_id, {}).get("threadTitle"),
    }


def try_bind_current_thread() -> dict[str, str] | None:
    try:
        summary = thread_summary("current")
    except SystemExit:
        return None
    bind_thread(summary["threadId"], summary["threadTitle"])
    return summary


def compress_whitespace(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def summarize_thread_title(title: str, fallback: str | None = None) -> str:
    lines = [compress_whitespace(line) for line in title.splitlines()]
    meaningful = [line for line in lines if line and not THREAD_ID_LINE_RE.fullmatch(line)]
    chosen = meaningful[0] if meaningful else next((line for line in lines if line), "")
    if chosen:
        if len(chosen) > 88:
            return f"{chosen[:85]}..."
        return chosen
    return fallback or "由 Codex 子线程同步"


def humanize_age(seconds: int) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes}m"
    hours = minutes // 60
    if hours < 24:
        return f"{hours}h"
    return f"{hours // 24}d"


def summarize_activity_text(text: str | None, *, limit: int = 72) -> str:
    value = compress_whitespace(str(text or "").strip())
    if not value:
        return ""
    if len(value) > limit:
        return f"{value[: limit - 3]}..."
    return value


def parse_function_arguments(raw_arguments: str | None) -> dict[str, Any]:
    text = str(raw_arguments or "").strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def safe_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def compact_shell_token(token: str) -> str:
    raw = str(token or "")
    if not raw:
        return raw
    leading = ""
    trailing = ""
    while raw and raw[0] in "\"'([{":
        leading += raw[0]
        raw = raw[1:]
    while raw and raw[-1] in "\"')],":
        trailing = raw[-1] + trailing
        raw = raw[:-1]
    if raw.startswith("/") and raw not in {"/bin/zsh", "/bin/bash"}:
        raw = Path(raw).name or raw
    return f"{leading}{raw}{trailing}"


def compact_command_text(command: str | None, *, limit: int = 56) -> str:
    text = compress_whitespace(str(command or "").strip())
    if not text:
        return "shell"

    if text.startswith("python3 - <<") or text.startswith("python - <<"):
        return "运行 Python 脚本"

    parts = [compact_shell_token(part) for part in text.split()]
    compacted = " ".join(parts)

    if compacted.startswith("sed -n") and compacted.split():
        tail = compacted.split()[-1].strip("\"'")
        if tail:
            return f"查看 {Path(tail).name or tail}"

    if compacted.startswith("rg "):
        return summarize_activity_text(compacted.replace("rg", "rg 检索", 1), limit=limit)

    return summarize_activity_text(compacted, limit=limit)


def tool_label_from_function_call(
    tool_name: str | None,
    arguments: dict[str, Any] | None = None,
    *,
    session_commands: dict[int, str] | None = None,
) -> str:
    name = str(tool_name or "").strip()
    args = arguments or {}
    session_commands = session_commands or {}

    if name == "exec_command":
        return compact_command_text(args.get("cmd"))
    if name == "write_stdin":
        session_id = safe_int(args.get("session_id"))
        if session_id is not None and session_id in session_commands:
            return session_commands[session_id]
        return f"轮询会话 {session_id}" if session_id is not None else "轮询终端"
    if name == "view_image":
        return f"查看图片 {Path(str(args.get('path') or 'image')).name}"
    if name == "read_thread_terminal":
        return "读取当前终端"
    if name == "update_plan":
        return "更新计划"
    if name.startswith("mcp__figma__"):
        return "读取 Figma"
    if name.startswith("automation_"):
        return "处理自动化"
    return summarize_activity_text(name.replace("_", " "), limit=40) or "工具调用"


def command_label_from_exec_payload(payload: dict[str, Any]) -> str:
    parsed_cmd = payload.get("parsed_cmd")
    if isinstance(parsed_cmd, list) and parsed_cmd:
        first = parsed_cmd[0]
        if isinstance(first, dict):
            cmd = first.get("cmd")
            name = first.get("name")
            action_type = str(first.get("type") or "")
            if action_type == "read" and name:
                return f"查看 {name}"
            if action_type == "list_files":
                target = first.get("path") or name or "目录"
                return f"浏览 {target}"
            if action_type == "search":
                return compact_command_text(cmd or "代码检索")
            if cmd:
                return compact_command_text(str(cmd))

    command = payload.get("command")
    if isinstance(command, list) and command:
        return compact_command_text(str(command[-1]))
    return compact_command_text(str(command or "shell"))


def tail_jsonl_objects(path: Path, *, max_lines: int = 320, max_bytes: int = 524288) -> list[dict[str, Any]]:
    if not path.exists():
        return []

    buffer = b""
    with path.open("rb") as handle:
        handle.seek(0, os.SEEK_END)
        position = handle.tell()
        while position > 0 and len(buffer) < max_bytes and buffer.count(b"\n") <= max_lines:
            chunk_size = min(65536, position, max_bytes - len(buffer))
            position -= chunk_size
            handle.seek(position)
            buffer = handle.read(chunk_size) + buffer
            if position == 0:
                break

    lines = buffer.decode("utf-8", errors="replace").splitlines()
    if position > 0 and lines:
        lines = lines[1:]

    payloads: list[dict[str, Any]] = []
    for line in lines[-max_lines:]:
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict):
            payloads.append(item)
    return payloads


def rollout_activity_snapshot(rollout_path: str | Path | None, *, now: datetime | None = None) -> dict[str, Any]:
    now = now or utc_now()
    if not rollout_path:
        return {}

    path = Path(rollout_path)
    if not path.exists():
        return {}

    stat = path.stat()
    cache_key = str(path)
    stamp = (stat.st_mtime_ns, stat.st_size)
    cached = ROLLOUT_ACTIVITY_CACHE.get(cache_key)
    if cached and cached.get("stamp") == stamp:
        return cached.get("data", {})

    items = tail_jsonl_objects(path)
    calls: dict[str, dict[str, Any]] = {}
    resolved_call_ids: set[str] = set()
    session_commands: dict[int, str] = {}

    last_user_at: datetime | None = None
    last_user_message = ""
    last_agent_at: datetime | None = None
    last_agent_message = ""
    last_task_started_at: datetime | None = None
    last_task_complete_at: datetime | None = None
    last_task_complete_message = ""
    last_search_at: datetime | None = None
    last_search_query = ""
    last_tool_event: dict[str, Any] | None = None
    unresolved_search: dict[str, Any] | None = None
    latest_activity_at: datetime | None = None

    def mark_latest(timestamp: datetime | None) -> None:
        nonlocal latest_activity_at
        if timestamp and (latest_activity_at is None or timestamp > latest_activity_at):
            latest_activity_at = timestamp

    def set_last_tool_event(event: dict[str, Any]) -> None:
        nonlocal last_tool_event
        timestamp = event.get("timestamp")
        if not isinstance(timestamp, datetime):
            return
        if last_tool_event is None or timestamp >= last_tool_event.get("timestamp", datetime.min.replace(tzinfo=timezone.utc)):
            last_tool_event = event
        mark_latest(timestamp)

    for item in items:
        timestamp = parse_dt(str(item.get("timestamp"))) if item.get("timestamp") else None
        payload = item.get("payload")
        if not isinstance(payload, dict):
            continue

        item_type = str(item.get("type") or "")
        payload_type = str(payload.get("type") or "")
        mark_latest(timestamp)

        if item_type == "response_item" and payload_type == "function_call":
            call_id = str(payload.get("call_id") or "").strip()
            if call_id:
                calls[call_id] = {
                    "name": str(payload.get("name") or ""),
                    "arguments": parse_function_arguments(payload.get("arguments")),
                    "timestamp": timestamp,
                }
            continue

        if item_type == "response_item" and payload_type == "function_call_output":
            call_id = str(payload.get("call_id") or "").strip()
            if call_id:
                resolved_call_ids.add(call_id)
            call = calls.get(call_id, {})
            tool_name = str(call.get("name") or "")
            arguments = call.get("arguments") if isinstance(call.get("arguments"), dict) else {}
            output = str(payload.get("output") or "")
            label = tool_label_from_function_call(tool_name, arguments, session_commands=session_commands)
            running_match = RUNNING_SESSION_RE.search(output)
            if running_match:
                session_id = safe_int(running_match.group(1))
                if session_id is not None:
                    session_commands[session_id] = label
                set_last_tool_event(
                    {
                        "timestamp": timestamp,
                        "status": "running",
                        "label": label,
                        "toolName": tool_name,
                    }
                )
                continue
            if tool_name == "write_stdin":
                session_id = safe_int(arguments.get("session_id"))
                if session_id is not None and session_id in session_commands:
                    label = session_commands[session_id]
            if PROCESS_EXIT_RE.search(output):
                set_last_tool_event(
                    {
                        "timestamp": timestamp,
                        "status": "completed",
                        "label": label,
                        "toolName": tool_name,
                    }
                )
            continue

        if item_type == "response_item" and payload_type == "web_search_call":
            query = summarize_activity_text(
                str((payload.get("action") or {}).get("query") or payload.get("query") or ""),
                limit=52,
            )
            status = str(payload.get("status") or "").strip().lower()
            if status == "completed":
                last_search_at = timestamp
                last_search_query = query
            else:
                unresolved_search = {"timestamp": timestamp, "query": query}
            continue

        if item_type != "event_msg":
            continue

        if payload_type == "user_message":
            last_user_at = timestamp
            last_user_message = summarize_activity_text(payload.get("message"), limit=66)
            continue

        if payload_type == "agent_message":
            last_agent_at = timestamp
            last_agent_message = summarize_activity_text(payload.get("message"), limit=66)
            continue

        if payload_type == "task_started":
            last_task_started_at = timestamp
            continue

        if payload_type == "task_complete":
            last_task_complete_at = timestamp
            last_task_complete_message = summarize_activity_text(payload.get("last_agent_message"), limit=66)
            continue

        if payload_type == "web_search_end":
            last_search_at = timestamp
            last_search_query = summarize_activity_text(payload.get("query"), limit=52)
            continue

        if payload_type == "exec_command_end":
            call_id = str(payload.get("call_id") or "").strip()
            if call_id:
                resolved_call_ids.add(call_id)
            set_last_tool_event(
                {
                    "timestamp": timestamp,
                    "status": str(payload.get("status") or "completed"),
                    "label": command_label_from_exec_payload(payload),
                    "toolName": "exec_command",
                }
            )

    pending_call: dict[str, Any] | None = None
    for call_id, info in calls.items():
        if call_id in resolved_call_ids:
            continue
        if pending_call is None or (
            isinstance(info.get("timestamp"), datetime)
            and info["timestamp"] >= pending_call.get("timestamp", datetime.min.replace(tzinfo=timezone.utc))
        ):
            pending_call = info

    pending_tool_label = ""
    pending_tool_timestamp: datetime | None = None
    if unresolved_search and isinstance(unresolved_search.get("timestamp"), datetime):
        pending_tool_label = f"检索 {unresolved_search.get('query') or '资料'}"
        pending_tool_timestamp = unresolved_search["timestamp"]

    if pending_call and isinstance(pending_call.get("timestamp"), datetime):
        candidate_label = tool_label_from_function_call(
            str(pending_call.get("name") or ""),
            pending_call.get("arguments") if isinstance(pending_call.get("arguments"), dict) else {},
            session_commands=session_commands,
        )
        if pending_tool_timestamp is None or pending_call["timestamp"] >= pending_tool_timestamp:
            pending_tool_label = candidate_label
            pending_tool_timestamp = pending_call["timestamp"]

    activity_at = latest_activity_at or parse_epochish(stat.st_mtime_ns)
    seconds_since_activity = max(0, int((now - activity_at).total_seconds()))
    turn_open = bool(last_task_started_at and (last_task_complete_at is None or last_task_started_at > last_task_complete_at))

    activity_kind = "idle"
    activity_label = "静默"
    headline = "最近没有新的线程活动。"
    lifecycle_hint = "waiting"
    signal_confidence = "low"
    status_reason = f"rollout 最近 {humanize_age(seconds_since_activity)} 没有新的有效事件。"

    if pending_tool_label and pending_tool_timestamp:
        activity_kind = "tool-running"
        activity_label = pending_tool_label
        headline = f"正在执行 {pending_tool_label}"
        lifecycle_hint = "running"
        signal_confidence = "high"
        status_reason = "最近一次工具调用尚未完成。"
    elif last_tool_event and last_tool_event.get("status") == "running":
        activity_kind = "tool-running"
        activity_label = str(last_tool_event.get("label") or "工具调用")
        headline = f"正在执行 {activity_label}"
        lifecycle_hint = "running"
        signal_confidence = "high"
        status_reason = "最近一次终端会话仍在运行。"
    elif turn_open:
        brief = last_user_message or "正在分析新指令"
        activity_kind = "turn-open"
        activity_label = "分析新指令"
        headline = f"收到新指令：{brief}"
        lifecycle_hint = "running"
        signal_confidence = "medium"
        status_reason = "最近一轮 task_started 之后还没有 task_complete。"
    elif last_tool_event and last_tool_event.get("label") and seconds_since_activity <= THREAD_RUNNING_IDLE_SEC:
        activity_kind = "tool-recent"
        activity_label = f"刚跑完 {last_tool_event['label']}"
        headline = f"刚跑完 {last_tool_event['label']}"
        lifecycle_hint = "running"
        signal_confidence = "medium"
        status_reason = "最近刚完成一次工具调用，线程大概率仍在继续处理。"
    elif last_search_query and last_search_at and seconds_since_activity <= THREAD_ACTIVITY_WARM_SEC:
        activity_kind = "search-recent"
        activity_label = "刚检索资料"
        headline = f"刚检索：{last_search_query}"
        lifecycle_hint = "running" if seconds_since_activity <= THREAD_RUNNING_IDLE_SEC else "waiting"
        signal_confidence = "medium"
        status_reason = "最近的有效活动是一次 web 搜索。"
    elif last_task_complete_at:
        reply = last_task_complete_message or last_agent_message
        activity_kind = "awaiting-instruction"
        activity_label = "等待新指令"
        headline = f"刚回包：{reply}" if reply else "本轮已回包，等待新指令。"
        lifecycle_hint = "waiting"
        signal_confidence = "high"
        status_reason = "最近一轮任务已经 task_complete，更像是在等待下一条指令。"
    elif last_agent_at:
        activity_kind = "assistant-recent"
        activity_label = "等待新指令"
        headline = f"上次回包：{last_agent_message}" if last_agent_message else "上次已回包。"
        lifecycle_hint = "waiting"
        signal_confidence = "medium"
        status_reason = "最近的有效活动是 assistant 消息。"
    elif last_user_at:
        activity_kind = "user-recent"
        activity_label = "等待回复"
        headline = f"等待回复：{last_user_message}" if last_user_message else "等待本轮回复。"
        lifecycle_hint = "running" if seconds_since_activity <= THREAD_ACTIVITY_WARM_SEC else "waiting"
        signal_confidence = "medium"
        status_reason = "最近的有效活动是 user 输入。"

    snapshot = {
        "lastActivityAt": isoformat_z(activity_at),
        "secondsSinceActivity": seconds_since_activity,
        "turnOpen": turn_open,
        "lastUserMessage": last_user_message or None,
        "lastAgentMessage": (last_task_complete_message or last_agent_message) or None,
        "lastSearchQuery": last_search_query or None,
        "activityKind": activity_kind,
        "activityLabel": activity_label,
        "headline": headline,
        "lifecycleHint": lifecycle_hint,
        "signalConfidence": signal_confidence,
        "statusReason": status_reason,
    }
    ROLLOUT_ACTIVITY_CACHE[cache_key] = {"stamp": stamp, "data": snapshot}
    return snapshot


def display_name_for_thread(row: sqlite3.Row) -> str:
    nickname = row["agent_nickname"]
    if nickname:
        return str(nickname)
    role = str(row["agent_role"] or "agent").strip() or "agent"
    short_id = str(row["child_thread_id"])[-4:]
    return f"{role.title()} {short_id}"


def lifecycle_for_edge_status(status: str) -> str:
    if status == "closed":
        return "done"
    return "running"


def activity_band_for_age(seconds_since_update: int, lifecycle: str) -> str:
    if lifecycle == "done":
        return "settled"
    if seconds_since_update <= 30:
        return "hot"
    if seconds_since_update <= THREAD_ACTIVITY_WARM_SEC:
        return "warm"
    if seconds_since_update <= THREAD_ACTIVITY_COLD_SEC:
        return "cool"
    return "cold"


def infer_thread_monitor(
    row: sqlite3.Row,
    now: datetime,
    *,
    rollout_activity: dict[str, Any] | None = None,
) -> dict[str, Any]:
    edge_status = str(row["status"] or "open")
    rollout_activity = rollout_activity or {}
    last_activity_at = (
        parse_dt(str(rollout_activity["lastActivityAt"]))
        if rollout_activity.get("lastActivityAt")
        else parse_epochish(row["updated_at"])
    )
    seconds_since_update = max(0, int((now - last_activity_at).total_seconds()))

    if edge_status == "closed":
        lifecycle = "done"
        lifecycle_source = "spawn-edge-status"
        signal_confidence = "high"
        status_reason = "spawn edge 已关闭，视为 done。"
    elif rollout_activity.get("lifecycleHint") == "running":
        lifecycle = "running"
        lifecycle_source = "rollout-activity"
        signal_confidence = str(rollout_activity.get("signalConfidence") or "medium")
        status_reason = str(rollout_activity.get("statusReason") or "rollout 显示线程仍在处理。")
    elif rollout_activity.get("lifecycleHint") == "waiting":
        lifecycle = "waiting"
        lifecycle_source = "rollout-activity"
        signal_confidence = str(rollout_activity.get("signalConfidence") or "medium")
        status_reason = str(rollout_activity.get("statusReason") or "rollout 显示线程更像在等待。")
    elif seconds_since_update <= THREAD_RUNNING_IDLE_SEC:
        lifecycle = "running"
        lifecycle_source = "spawn-edge+updated-at"
        signal_confidence = "medium"
        status_reason = f"子线程在 {humanize_age(seconds_since_update)} 内仍有活动，按 running 处理。"
    else:
        lifecycle = "waiting"
        lifecycle_source = "spawn-edge+updated-at"
        signal_confidence = "medium"
        status_reason = f"子线程已静默 {humanize_age(seconds_since_update)}，按 waiting 处理。"

    return {
        "lifecycle": lifecycle,
        "lifecycleSource": lifecycle_source,
        "signalConfidence": signal_confidence,
        "edgeStatus": edge_status,
        "activityBand": activity_band_for_age(seconds_since_update, lifecycle),
        "secondsSinceUpdate": seconds_since_update,
        "lastCodexActivityAt": isoformat_z(last_activity_at),
        "statusReason": status_reason,
        "activityLabel": rollout_activity.get("activityLabel"),
        "headline": rollout_activity.get("headline"),
        "activityKind": rollout_activity.get("activityKind"),
        "lastUserMessage": rollout_activity.get("lastUserMessage"),
        "lastAgentMessage": rollout_activity.get("lastAgentMessage"),
    }


def latest_agent_activity_at(agents: list[dict[str, Any]]) -> str | None:
    latest: datetime | None = None
    for agent in agents:
        value = agent.get("lastCodexActivityAt") or agent.get("updatedAt")
        if not value:
            continue
        try:
            parsed = parse_dt(str(value))
        except ValueError:
            continue
        if latest is None or parsed > latest:
            latest = parsed
    return isoformat_z(latest) if latest else None


def clamp_market_score(value: float | int) -> int:
    return max(0, min(100, round(float(value))))


def synthetic_market_signal(thread_state: str | None, activity_kind: str | None) -> dict[str, int]:
    state = str(thread_state or "idle").strip().lower() or "idle"
    kind = str(activity_kind or "idle").strip().lower() or "idle"

    state_base = {
        "live": {"liquidity": 18, "volatility": 18, "interrupt": 14},
        "watch": {"liquidity": 34, "volatility": 10, "interrupt": 8},
        "settled": {"liquidity": 24, "volatility": 7, "interrupt": 4},
        "idle": {"liquidity": 6, "volatility": 2, "interrupt": 1},
    }.get(state, {"liquidity": 10, "volatility": 6, "interrupt": 4})

    activity_adjust = {
        "tool-running": {"liquidity": 12, "volatility": 10, "interrupt": 6},
        "turn-open": {"liquidity": 2, "volatility": 18, "interrupt": 24},
        "tool-recent": {"liquidity": 6, "volatility": 12, "interrupt": 14},
        "search-recent": {"liquidity": 4, "volatility": 10, "interrupt": 11},
        "awaiting-instruction": {"liquidity": 12, "volatility": -4, "interrupt": -4},
        "assistant-recent": {"liquidity": 8, "volatility": -2, "interrupt": -3},
        "user-recent": {"liquidity": 2, "volatility": 10, "interrupt": 14},
        "idle": {"liquidity": 0, "volatility": 0, "interrupt": 0},
    }.get(kind, {"liquidity": 0, "volatility": 0, "interrupt": 0})

    return {
        "liquidity": clamp_market_score(state_base["liquidity"] + activity_adjust["liquidity"]),
        "volatility": clamp_market_score(state_base["volatility"] + activity_adjust["volatility"]),
        "interruptRisk": clamp_market_score(state_base["interrupt"] + activity_adjust["interrupt"]),
    }


def apply_activity_overlay_to_market(
    market: dict[str, Any],
    thread_state: str | None,
    activity_kind: str | None,
    *,
    weight: float = 0.32,
) -> dict[str, Any]:
    overlay = synthetic_market_signal(thread_state, activity_kind)
    return {
        "liquidity": clamp_market_score(market.get("liquidity", 0) * (1 - weight) + overlay["liquidity"] * weight),
        "volatility": clamp_market_score(market.get("volatility", 0) * (1 - weight) + overlay["volatility"] * weight),
        "interruptRisk": clamp_market_score(
            market.get("interruptRisk", 0) * (1 - weight) + overlay["interruptRisk"] * weight,
        ),
    }


def summarize_thread_signals(thread_markets: list[dict[str, Any]]) -> dict[str, int]:
    summary = {
        "threadCount": len(thread_markets),
        "liveThreads": 0,
        "watchThreads": 0,
        "settledThreads": 0,
        "idleThreads": 0,
        "toolRunningCount": 0,
        "turnOpenCount": 0,
        "toolRecentCount": 0,
        "searchCount": 0,
        "awaitingCount": 0,
        "userRecentCount": 0,
    }
    for thread in thread_markets:
        state = str(thread.get("threadState") or "idle").lower()
        if state == "live":
            summary["liveThreads"] += 1
        elif state == "watch":
            summary["watchThreads"] += 1
        elif state == "settled":
            summary["settledThreads"] += 1
        else:
            summary["idleThreads"] += 1

        kind = str(thread.get("activityKind") or "").lower()
        if kind == "tool-running":
            summary["toolRunningCount"] += 1
        elif kind == "turn-open":
            summary["turnOpenCount"] += 1
        elif kind == "tool-recent":
            summary["toolRecentCount"] += 1
        elif kind == "search-recent":
            summary["searchCount"] += 1
        elif kind in {"awaiting-instruction", "assistant-recent"}:
            summary["awaitingCount"] += 1
        elif kind == "user-recent":
            summary["userRecentCount"] += 1
    return summary


def market_snapshot_from_threads(thread_markets: list[dict[str, Any]]) -> dict[str, Any]:
    if not thread_markets:
        return {"liquidity": 0, "volatility": 0, "interruptRisk": 0}

    weighted_rows: list[tuple[float, dict[str, Any]]] = []
    for thread in thread_markets:
        state = str(thread.get("threadState") or "idle").lower()
        weight = {
            "live": 1.0,
            "watch": 0.95,
            "settled": 0.7,
            "idle": 0.3,
        }.get(state, 0.5)
        weighted_rows.append((weight, thread.get("market") or {}))

    total_weight = sum(weight for weight, _ in weighted_rows) or 1.0
    liquidity = sum(weight * float(row.get("liquidity", 0)) for weight, row in weighted_rows) / total_weight
    volatility = sum(weight * float(row.get("volatility", 0)) for weight, row in weighted_rows) / total_weight
    interrupt = max((float(row.get("interruptRisk", 0)) for _, row in weighted_rows), default=0.0)
    return {
        "liquidity": clamp_market_score(liquidity),
        "volatility": clamp_market_score(volatility),
        "interruptRisk": clamp_market_score(interrupt),
    }


def market_snapshot_from_agents(agents: list[dict[str, Any]], shock: int = 0) -> dict[str, Any]:
    active = [agent for agent in agents if agent.get("lifecycle") == "running"]
    total_liquidity = min(100, sum(int(agent.get("liquidityScore", 0)) for agent in active))
    if active:
        total_weight = sum(max(1, int(agent.get("liquidityScore", 0))) for agent in active)
        volatility = sum(
            int(agent.get("volatilityScore", 0)) * max(1, int(agent.get("liquidityScore", 0)))
            for agent in active
        ) / total_weight
        interrupt = max(int(agent.get("interruptScore", 0)) for agent in active)
    else:
        volatility = 0
        interrupt = 0

    market = {
        "liquidity": min(100, round(total_liquidity)),
        "volatility": min(100, round(volatility + shock)),
        "interruptRisk": min(100, round(interrupt + shock)),
    }
    market["mintRate"] = max(0, math.floor(market["liquidity"] / 12))

    if not active:
        regime = "Risk-Off"
    elif market["interruptRisk"] >= 75:
        regime = "Risk-Off"
    elif market["volatility"] >= 65:
        regime = "Scalp-Only"
    elif market["liquidity"] >= 70 and market["volatility"] < 45 and market["interruptRisk"] < 45:
        regime = "Swing-Open"
    else:
        regime = "Short-Bias"

    market["regime"] = regime
    market["marketCall"] = build_market_call(market)
    return market


def market_snapshot_from_state(
    agents: list[dict[str, Any]],
    thread_markets: list[dict[str, Any]],
    *,
    shock: int = 0,
) -> dict[str, Any]:
    agent_market = market_snapshot_from_agents(agents, shock=0)
    thread_market = market_snapshot_from_threads(thread_markets)
    signals = summarize_thread_signals(thread_markets)
    has_live_agents = any(agent.get("lifecycle") == "running" for agent in agents)

    if has_live_agents and thread_markets:
        liquidity = agent_market["liquidity"] * 0.56 + thread_market["liquidity"] * 0.44
        volatility = agent_market["volatility"] * 0.62 + thread_market["volatility"] * 0.38
        interrupt = max(
            agent_market["interruptRisk"],
            round(agent_market["interruptRisk"] * 0.68 + thread_market["interruptRisk"] * 0.32),
        )
    elif thread_markets:
        liquidity = thread_market["liquidity"]
        volatility = thread_market["volatility"]
        interrupt = thread_market["interruptRisk"]
    else:
        liquidity = agent_market["liquidity"]
        volatility = agent_market["volatility"]
        interrupt = agent_market["interruptRisk"]

    liquidity += (
        signals["watchThreads"] * 4
        + signals["settledThreads"] * 2
        + signals["toolRunningCount"] * 3
        + signals["awaitingCount"] * 3
    )
    liquidity -= signals["turnOpenCount"] * 9 + signals["userRecentCount"] * 4

    volatility += signals["liveThreads"] * 2 + signals["toolRunningCount"] * 5 + signals["toolRecentCount"] * 4
    volatility += signals["searchCount"] * 4 + signals["turnOpenCount"] * 8
    volatility -= signals["awaitingCount"] * 4 + signals["settledThreads"] * 2

    interrupt += signals["turnOpenCount"] * 11 + signals["toolRecentCount"] * 6 + signals["userRecentCount"] * 5
    interrupt += signals["searchCount"] * 4 + max(0, signals["liveThreads"] - 1) * 3
    interrupt -= signals["awaitingCount"] * 4 + signals["settledThreads"] * 3

    market = {
        "liquidity": clamp_market_score(liquidity),
        "volatility": clamp_market_score(volatility + shock),
        "interruptRisk": clamp_market_score(
            max(interrupt, signals["liveThreads"] * 4 + signals["toolRunningCount"] * 2) + shock,
        ),
        "signalSummary": signals,
    }

    mint_base = (
        market["liquidity"] * 0.11
        + signals["watchThreads"] * 1.9
        + signals["settledThreads"] * 1.1
        + signals["awaitingCount"] * 1.6
        - market["volatility"] * 0.04
        - market["interruptRisk"] * 0.045
    )
    market["mintRate"] = max(0, int(round(mint_base)))

    if market["interruptRisk"] >= 78 or signals["turnOpenCount"] >= 2:
        regime = "Risk-Off"
    elif market["volatility"] >= 68 or (signals["toolRunningCount"] >= 2 and signals["turnOpenCount"] >= 1):
        regime = "Scalp-Only"
    elif (
        market["liquidity"] >= 68
        and market["volatility"] < 44
        and market["interruptRisk"] < 38
        and (signals["watchThreads"] + signals["awaitingCount"]) >= max(1, signals["liveThreads"])
    ):
        regime = "Swing-Open"
    else:
        regime = "Short-Bias"

    market["regime"] = regime
    market["marketCall"] = build_market_call(market)
    return market


def market_scope_agents(session: dict[str, Any], settings: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    settings = settings or load_settings()
    agents = session.get("agents", [])
    manual_agents = [agent for agent in agents if agent.get("source") != "codex"]
    watch_ids = normalize_thread_ids(settings.get("watchThreadIds"))
    if watch_ids:
        return [
            agent
            for agent in agents
            if agent.get("source") == "codex" and agent.get("parentThreadId") in watch_ids
        ]
    bound_thread_id = str(settings.get("boundThreadId") or "").strip()
    if bound_thread_id:
        return [
            agent
            for agent in agents
            if agent.get("source") == "codex" and agent.get("parentThreadId") == bound_thread_id
        ]
    return manual_agents


def thread_heat_label(agents: list[dict[str, Any]], metadata: dict[str, Any] | None = None) -> str:
    metadata = metadata or {}
    order = ("hot", "warm", "cool", "cold", "settled")
    present = {str(agent.get("codexActivityBand") or agent.get("activityBand") or "") for agent in agents}
    for label in order:
        if label in present:
            return label.upper()
    kind = str(metadata.get("activityKind") or "").strip().lower()
    if kind in {"tool-running", "turn-open"}:
        return "HOT"
    if kind in {"tool-recent", "search-recent", "user-recent"}:
        return "WARM"
    if kind in {"awaiting-instruction", "assistant-recent"}:
        return "COOL"
    return "IDLE"


def thread_primary_agent(agents: list[dict[str, Any]]) -> dict[str, Any] | None:
    def activity_rank(agent: dict[str, Any]) -> int:
        kind = str(agent.get("codexActivityKind") or "").lower()
        return {
            "tool-running": 0,
            "turn-open": 1,
            "tool-recent": 2,
            "search-recent": 3,
            "user-recent": 4,
            "awaiting-instruction": 5,
            "assistant-recent": 6,
            "idle": 7,
        }.get(kind, 8)

    if not agents:
        return None

    return sorted(
        agents,
        key=lambda agent: (
            _agent_lifecycle_rank(agent),
            activity_rank(agent),
            _agent_age_rank(agent),
            str(agent.get("name") or ""),
        ),
    )[0]


def build_thread_activity_summary(
    thread_id: str,
    agents: list[dict[str, Any]],
    metadata: dict[str, Any] | None = None,
) -> tuple[str, str]:
    metadata = metadata or {}
    primary = thread_primary_agent(agents)
    if primary:
        agent_name = summarize_activity_text(primary.get("name"), limit=16) or "Agent"
        agent_label = summarize_activity_text(
            primary.get("codexActivityLabel") or primary.get("activityLabel") or primary.get("lastEvent"),
            limit=36,
        )
        agent_headline = summarize_activity_text(
            primary.get("codexActivityHeadline") or primary.get("headline") or primary.get("lastEvent"),
            limit=88,
        )
        if agent_label:
            return f"{agent_name} · {agent_label}", agent_headline or agent_label
        return agent_name, agent_headline or "并行线程活跃中。"

    metadata_label = summarize_activity_text(metadata.get("activityLabel"), limit=36)
    metadata_headline = summarize_activity_text(metadata.get("headline"), limit=88)
    if metadata_label or metadata_headline:
        return metadata_label or "主线程活动", metadata_headline or metadata_label

    short_id = thread_id[-6:]
    return f"#{short_id} · 静默", "尚未检测到并行 agent。"


def thread_activity_kind(
    agents: list[dict[str, Any]],
    metadata: dict[str, Any] | None = None,
) -> str:
    metadata = metadata or {}
    primary = thread_primary_agent(agents)
    if primary and str(primary.get("codexActivityKind") or primary.get("activityKind") or "").strip():
        return str(primary.get("codexActivityKind") or primary.get("activityKind") or "").strip().lower()
    return str(metadata.get("activityKind") or "idle").strip().lower() or "idle"


def thread_state_for_market(
    agents: list[dict[str, Any]],
    metadata: dict[str, Any] | None = None,
) -> str:
    metadata = metadata or {}
    if any(agent.get("lifecycle") == "running" for agent in agents):
        return "live"
    if any(agent.get("lifecycle") == "waiting" for agent in agents):
        return "watch"
    if agents:
        return "settled"
    lifecycle_hint = str(metadata.get("lifecycleHint") or "").strip().lower()
    if lifecycle_hint == "running":
        return "live"
    if lifecycle_hint == "waiting":
        return "watch"
    return "idle"


def build_thread_markets(session: dict[str, Any], settings: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    settings = settings or load_settings()
    watch_ids = normalize_thread_ids(settings.get("watchThreadIds"))
    if not watch_ids:
        return []

    metadata = load_thread_metadata(watch_ids)
    grouped: dict[str, list[dict[str, Any]]] = {thread_id: [] for thread_id in watch_ids}
    for agent in market_scope_agents(session, settings):
        thread_id = str(agent.get("parentThreadId") or "").strip()
        if thread_id in grouped:
            grouped[thread_id].append(agent)

    rows: list[dict[str, Any]] = []
    for thread_id in watch_ids:
        agents = grouped.get(thread_id, [])
        thread_metadata = metadata.get(thread_id, {})
        thread_state = thread_state_for_market(agents, thread_metadata)
        activity_kind = thread_activity_kind(agents, thread_metadata)
        if agents:
            thread_market = apply_activity_overlay_to_market(
                market_snapshot_from_agents(agents, shock=0),
                thread_state,
                activity_kind,
                weight=0.26,
            )
        else:
            thread_market = synthetic_market_signal(thread_state, activity_kind)
        running_count = sum(1 for agent in agents if agent.get("lifecycle") == "running")
        waiting_count = sum(1 for agent in agents if agent.get("lifecycle") == "waiting")
        done_count = sum(1 for agent in agents if agent.get("lifecycle") == "done")
        last_activity_at = latest_agent_activity_at(agents) or thread_metadata.get("updatedAt")
        activity_label, headline = build_thread_activity_summary(thread_id, agents, thread_metadata)
        signal_confidence = thread_signal_confidence(agents, thread_metadata)
        rows.append(
            {
                "threadId": thread_id,
                "threadTitle": thread_metadata.get("threadTitle", thread_id),
                "updatedAt": thread_metadata.get("updatedAt"),
                "agentCount": len(agents),
                "runningCount": running_count,
                "waitingCount": waiting_count,
                "doneCount": done_count,
                "heat": thread_heat_label(agents, thread_metadata | {"activityKind": activity_kind}),
                "threadState": thread_state,
                "activityKind": activity_kind,
                "signalConfidence": signal_confidence,
                "lastActivityAt": last_activity_at,
                "market": thread_market,
                "activityLabel": activity_label,
                "headline": headline
                if agents or thread_metadata.get("headline")
                else (
                    f"{done_count} 个子线程已收盘。" if done_count else "尚未检测到并行 agent。"
                ),
            }
        )
    return rows


def annotate_thread_results(
    threads: list[dict[str, Any]],
    settings: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    settings = settings or load_settings()
    watch_ids = normalize_thread_ids(settings.get("watchThreadIds"))
    selected_thread_id = selected_watch_thread_id(settings)
    return [
        {
            **item,
            "inWatchlist": item["threadId"] in watch_ids,
            "selected": item["threadId"] == selected_thread_id,
        }
        for item in threads
    ]


def _agent_lifecycle_rank(agent: dict[str, Any]) -> int:
    return {"running": 0, "waiting": 1, "done": 2}.get(str(agent.get("lifecycle") or ""), 3)


def _agent_band_rank(agent: dict[str, Any]) -> int:
    band = str(agent.get("codexActivityBand") or agent.get("activityBand") or "").lower()
    return {"hot": 0, "warm": 1, "cool": 2, "cold": 3, "settled": 4}.get(band, 5)


def _agent_age_rank(agent: dict[str, Any]) -> int:
    value = agent.get("codexSecondsSinceUpdate", agent.get("secondsSinceUpdate"))
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 10**9


def sort_agents_for_display(agents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        agents,
        key=lambda agent: (
            _agent_lifecycle_rank(agent),
            _agent_band_rank(agent),
            _agent_age_rank(agent),
            str(agent.get("name") or ""),
        ),
    )


def build_agent_groups(
    session: dict[str, Any],
    settings: dict[str, Any] | None = None,
    *,
    thread_markets: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    settings = settings or load_settings()
    selected_thread_id = selected_watch_thread_id(settings)
    groups: list[dict[str, Any]] = []
    thread_markets = thread_markets if thread_markets is not None else build_thread_markets(session, settings)
    agents = market_scope_agents(session, settings)

    if thread_markets:
        grouped: dict[str, list[dict[str, Any]]] = {}
        for agent in agents:
            thread_id = str(agent.get("parentThreadId") or "").strip()
            if thread_id:
                grouped.setdefault(thread_id, []).append(agent)

        for thread in thread_markets:
            thread_id = thread["threadId"]
            scoped_agents = []
            for agent in sort_agents_for_display(grouped.get(thread_id, [])):
                scoped_agents.append(
                    {
                        **agent,
                        "threadId": thread_id,
                        "threadTitle": thread["threadTitle"],
                        "threadHeat": thread.get("heat"),
                        "threadSelected": thread_id == selected_thread_id,
                    }
                )
            groups.append(
                {
                    **thread,
                    "selected": thread_id == selected_thread_id,
                    "agents": scoped_agents,
                    "emptyState": "该线程当前没有可展示的子 agent。",
                }
            )
    elif agents:
        scoped_agents = []
        for agent in sort_agents_for_display(agents):
            scoped_agents.append(
                {
                    **agent,
                    "threadId": "local-ledger",
                    "threadTitle": "Local Ledger",
                    "threadHeat": "LOCAL",
                    "threadSelected": True,
                }
            )
        groups.append(
            {
                "threadId": "local-ledger",
                "threadTitle": "Local Ledger",
                "updatedAt": session.get("session", {}).get("updatedAt"),
                "agentCount": len(scoped_agents),
                "runningCount": sum(1 for agent in scoped_agents if agent.get("lifecycle") == "running"),
                "waitingCount": sum(1 for agent in scoped_agents if agent.get("lifecycle") == "waiting"),
                "doneCount": sum(1 for agent in scoped_agents if agent.get("lifecycle") == "done"),
                "heat": thread_heat_label(scoped_agents),
                "lastActivityAt": latest_agent_activity_at(scoped_agents),
                "market": market_snapshot_from_agents(scoped_agents, shock=0),
                "headline": "当前仅展示本地账本 agent。",
                "selected": True,
                "agents": scoped_agents,
                "emptyState": "当前本地账本没有 agent。",
            }
        )

    def group_sort_key(group: dict[str, Any]) -> tuple[Any, ...]:
        state_rank = (
            0
            if group.get("selected")
            else 1
            if int(group.get("runningCount", 0)) > 0
            else 2
            if int(group.get("waitingCount", 0)) > 0
            else 3
            if int(group.get("agentCount", 0)) > 0
            else 4
        )
        updated_at = parse_dt(str(group.get("updatedAt") or "1970-01-01T00:00:00Z"))
        return (
            state_rank,
            -int(group.get("agentCount", 0)),
            -int(updated_at.timestamp()),
            str(group.get("threadTitle") or ""),
        )

    return sorted(groups, key=group_sort_key)


def build_active_agents(agent_groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    flat: list[dict[str, Any]] = []
    for group in agent_groups:
        flat.extend(group.get("agents", []))
    return sort_agents_for_display(flat)


def build_codex_monitor_summary(
    session: dict[str, Any],
    settings: dict[str, Any] | None = None,
    *,
    thread_markets: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    settings = settings or load_settings()
    existing = session.get("codexMonitor", {})
    monitor = default_codex_monitor()
    if isinstance(existing, dict):
        monitor.update(existing)

    watch_ids = normalize_thread_ids(settings.get("watchThreadIds"))
    selected_thread_id = selected_watch_thread_id(settings)
    bound_thread_id = selected_thread_id
    thread_markets = thread_markets if thread_markets is not None else build_thread_markets(session, settings)
    thread_by_id = {row["threadId"]: row for row in thread_markets}
    bound_thread_title = thread_by_id.get(bound_thread_id or "", {}).get("threadTitle") or str(settings.get("boundThreadTitle") or "").strip() or None
    bound_thread_bound_at = settings.get("boundThreadBoundAt")
    selected_thread_row = thread_by_id.get(selected_thread_id or "", {}) if selected_thread_id else {}

    monitor["watchThreadIds"] = watch_ids
    monitor["selectedThreadId"] = selected_thread_id
    monitor["selectedThreadTitle"] = bound_thread_title
    monitor["selectedThreadHeadline"] = selected_thread_row.get("headline")
    monitor["selectedThreadActivityLabel"] = selected_thread_row.get("activityLabel")
    monitor["threads"] = thread_markets
    monitor["recentThreads"] = annotate_thread_results(
        list_recent_parent_threads(limit=THREAD_FINDER_DEFAULT_LIMIT),
        settings,
    )
    monitor["boundThreadId"] = bound_thread_id
    monitor["boundThreadTitle"] = bound_thread_title
    monitor["boundThreadBoundAt"] = bound_thread_bound_at

    scoped_agents = market_scope_agents(session, settings)

    running_count = sum(1 for agent in scoped_agents if agent.get("lifecycle") == "running")
    waiting_count = sum(1 for agent in scoped_agents if agent.get("lifecycle") == "waiting")
    done_count = sum(1 for agent in scoped_agents if agent.get("lifecycle") == "done")

    monitor["agentCount"] = len(scoped_agents)
    monitor["runningCount"] = running_count
    monitor["waitingCount"] = waiting_count
    monitor["doneCount"] = done_count
    monitor["lastActivityAt"] = latest_agent_activity_at(scoped_agents)

    if not watch_ids and not bound_thread_id:
        monitor["status"] = "local-only"
        monitor["headline"] = "尚未绑定 Codex 线程，当前只显示本地账本。"
    elif watch_ids and not scoped_agents:
        label = bound_thread_title or selected_thread_id or watch_ids[0]
        monitor["status"] = "watchlist-idle"
        if selected_thread_row.get("headline"):
            monitor["headline"] = f"主市场「{label}」{selected_thread_row['headline']}"
        else:
            monitor["headline"] = f"已接入 {len(watch_ids)} 个线程；当前选中「{label}」，但还没有检测到并行 agent。"
    elif not scoped_agents:
        label = bound_thread_title or bound_thread_id
        monitor["status"] = "bound-idle"
        if selected_thread_row.get("headline"):
            monitor["headline"] = f"主市场「{label}」{selected_thread_row['headline']}"
        else:
            monitor["headline"] = f"已绑定当前 Codex 线程「{label}」，但还没有检测到并行 agent。"
    elif running_count > 0:
        monitor["status"] = "live"
        if selected_thread_row.get("headline") and bound_thread_title:
            monitor["headline"] = f"主市场「{bound_thread_title}」{selected_thread_row['headline']}"
        else:
            monitor["headline"] = (
                f"{len(watch_ids) or 1} 个市场联动中，{running_count} 个 agent 正在成交，{waiting_count} 个挂单等待。"
            )
    elif waiting_count > 0:
        monitor["status"] = "watch"
        if selected_thread_row.get("headline") and bound_thread_title:
            monitor["headline"] = f"主市场「{bound_thread_title}」{selected_thread_row['headline']}"
        else:
            monitor["headline"] = f"{len(watch_ids) or 1} 个市场进入观察席，{waiting_count} 个 agent 等待回包。"
    else:
        monitor["status"] = "settled"
        if selected_thread_row.get("headline") and bound_thread_title:
            monitor["headline"] = f"主市场「{bound_thread_title}」{selected_thread_row['headline']}"
        else:
            monitor["headline"] = f"{len(watch_ids) or 1} 个市场已收盘，本轮共结算 {done_count} 个 agent。"

    return monitor


def market_event_thread_label(thread: dict[str, Any]) -> str:
    thread_id = str(thread.get("threadId") or "").strip()
    fallback = f"#{thread_id[-6:]}" if thread_id else "某线程"
    title = summarize_thread_title(str(thread.get("threadTitle") or ""), fallback=fallback)
    return summarize_activity_text(title, limit=28)


def thread_state_event_payload(
    previous_state: str | None,
    next_state: str,
    thread: dict[str, Any],
) -> tuple[str, str, str] | None:
    label = market_event_thread_label(thread)
    normalized_next = str(next_state or "idle").strip().lower() or "idle"
    normalized_previous = str(previous_state or "").strip().lower() or None

    if normalized_previous is None:
        if normalized_next == "live":
            return ("thread_listed", f"{label} 新挂牌到 LIVE，后台跑单开始成交。", "info")
        if normalized_next == "watch":
            return ("thread_listed", f"{label} 新挂进 WATCH，先在观察席等回包。", "info")
        if normalized_next == "settled":
            return ("thread_listed", f"{label} 已纳入台面，但本轮已经收盘。", "info")
        return None

    if normalized_previous == normalized_next:
        return None
    if normalized_next == "live":
        return ("thread_live", f"{label} 拉回 LIVE，后台单子重新成交。", "info")
    if normalized_next == "watch":
        return ("thread_watch", f"{label} 退到 WATCH，盘面转入等回包。", "info")
    if normalized_next == "settled":
        return ("thread_settled", f"{label} 本轮收盘，盘面暂时结算。", "info")
    if normalized_next == "idle":
        return ("thread_idle", f"{label} 暂时静默，盘口信号归零。", "info")
    return None


def thread_activity_event_payload(
    previous_kind: str | None,
    next_kind: str,
    thread: dict[str, Any],
) -> tuple[str, str, str] | None:
    label = market_event_thread_label(thread)
    normalized_next = str(next_kind or "idle").strip().lower() or "idle"
    normalized_previous = str(previous_kind or "").strip().lower() or None
    if normalized_previous == normalized_next:
        return None
    if normalized_next == "turn-open":
        return ("thread_turn_open", f"{label} 收到新指令，盘口开始插针。", "warn")
    if normalized_next == "tool-running":
        return ("thread_tool_run", f"{label} 开始后台跑单，流动性正在抬升。", "info")
    if normalized_next == "awaiting-instruction":
        return ("thread_awaiting", f"{label} 刚回包，重新坐回观察席。", "info")
    return None


def strategy_shift_event_payload(
    previous_strategy_desk: dict[str, Any],
    strategy_desk: dict[str, Any],
) -> tuple[str, str, str] | None:
    previous_band = str(previous_strategy_desk.get("windowBand") or "").strip().upper()
    band = str(strategy_desk.get("windowBand") or "").strip().upper()
    previous_seat = str(previous_strategy_desk.get("seatSize") or "").strip().upper()
    seat = str(strategy_desk.get("seatSize") or "").strip().upper()
    previous_confidence = str(previous_strategy_desk.get("confidence") or "").strip().upper()
    confidence = str(strategy_desk.get("confidence") or "").strip().upper()

    if not previous_band or not band:
        return None

    window_label = str(strategy_desk.get("windowLabel") or band or "-")
    band_label = str(strategy_desk.get("windowBandLabel") or band or "-")
    seat_label = str(strategy_desk.get("seatLabel") or seat or "-")
    confidence_label = str(strategy_desk.get("confidenceLabel") or confidence or "-")

    if band != previous_band:
        if window_band_rank(band) > window_band_rank(previous_band):
            return (
                "window_opened",
                f"摸鱼窗口扩大到 {band_label} · {window_label}，建议 {seat_label}。",
                "info",
            )
        severity = "warn" if band == "NOPE" else "info"
        return (
            "window_tightened",
            f"摸鱼窗口收窄到 {band_label} · {window_label}，先按 {seat_label} 处理。",
            severity,
        )

    if seat != previous_seat:
        return (
            "seat_shifted",
            f"台面仓位切到 {seat_label}，当前把握 {confidence_label}。",
            "info",
        )

    if confidence != previous_confidence:
        direction = "抬升" if confidence_rank(confidence) > confidence_rank(previous_confidence) else "回落"
        severity = "info" if direction == "抬升" else "warn"
        return (
            "confidence_shifted",
            f"盘面把握{direction}到 {confidence_label}，当前窗口 {window_label}。",
            severity,
        )
    return None


def emit_market_tape_events(
    previous_thread_markets: list[dict[str, Any]],
    thread_markets: list[dict[str, Any]],
    previous_strategy_desk: dict[str, Any],
    strategy_desk: dict[str, Any],
    previous_monitor: dict[str, Any],
    codex_monitor: dict[str, Any],
) -> None:
    previous_by_id = {
        str(item.get("threadId") or "").strip(): item for item in previous_thread_markets if item.get("threadId")
    }
    current_by_id = {
        str(item.get("threadId") or "").strip(): item for item in thread_markets if item.get("threadId")
    }

    previous_selected_id = str(previous_monitor.get("selectedThreadId") or "").strip()
    selected_id = str(codex_monitor.get("selectedThreadId") or "").strip()
    if previous_selected_id and selected_id and selected_id != previous_selected_id:
        selected_label = summarize_activity_text(
            str(codex_monitor.get("selectedThreadTitle") or current_by_id.get(selected_id, {}).get("threadTitle") or ""),
            limit=28,
        )
        if selected_label:
            append_event("focus_shifted", f"主市场切换到「{selected_label}」，交易席重新聚焦。")

    if not previous_by_id and current_by_id:
        selected_label = summarize_activity_text(
            str(codex_monitor.get("selectedThreadTitle") or next(iter(current_by_id.values())).get("threadTitle") or ""),
            limit=28,
        )
        append_event(
            "watchlist_opened",
            f"已接入 {len(current_by_id)} 个线程市场，主市场挂上「{selected_label or '当前线程'}」。",
        )
    else:
        for thread in thread_markets:
            thread_id = str(thread.get("threadId") or "").strip()
            previous_thread = previous_by_id.get(thread_id)
            state_payload = thread_state_event_payload(
                str(previous_thread.get("threadState") or "").strip().lower() if previous_thread else None,
                str(thread.get("threadState") or "").strip().lower(),
                thread,
            )
            if state_payload:
                event_type, message, severity = state_payload
                append_event(event_type, message, severity=severity)
                continue
            activity_payload = thread_activity_event_payload(
                str(previous_thread.get("activityKind") or "").strip().lower() if previous_thread else None,
                str(thread.get("activityKind") or "").strip().lower(),
                thread,
            )
            if activity_payload:
                event_type, message, severity = activity_payload
                append_event(event_type, message, severity=severity)

    strategy_payload = strategy_shift_event_payload(previous_strategy_desk, strategy_desk)
    if strategy_payload:
        event_type, message, severity = strategy_payload
        append_event(event_type, message, severity=severity)


def dashboard_agents(session: dict[str, Any], settings: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    settings = settings or load_settings()
    agents = session.get("agents", [])
    manual_agents = [agent for agent in agents if agent.get("source") != "codex"]
    selected_thread_id = selected_watch_thread_id(settings)
    if not selected_thread_id:
        bound_thread_id = str(settings.get("boundThreadId") or "").strip()
        if not bound_thread_id:
            return manual_agents
        return [
            agent
            for agent in agents
            if agent.get("source") == "codex" and agent.get("parentThreadId") == bound_thread_id
        ]
    return [
        agent
        for agent in agents
        if agent.get("source") == "codex" and agent.get("parentThreadId") == selected_thread_id
    ]


def load_thread_payload_agents(
    *,
    thread_selector: str | None,
    include_closed: bool = False,
    state_db: Path | None = None,
) -> dict[str, Any]:
    thread_id = resolve_thread_selector(thread_selector)
    db_path = codex_state_db_path(state_db)
    if not db_path.exists():
        raise SystemExit(f"Codex state db not found: {db_path}")
    thread_name_index = load_session_thread_name_index()

    connection = sqlite3.connect(str(db_path))
    connection.row_factory = sqlite3.Row
    try:
        parent = connection.execute(
            "select id, title, first_user_message, updated_at from threads where id = ?",
            (thread_id,),
        ).fetchone()
        if parent is None:
            raise SystemExit(f"Unknown Codex thread id: {thread_id}")

        sql = """
            select
              e.parent_thread_id,
              e.child_thread_id,
              e.status,
              t.title,
              t.rollout_path,
              t.agent_nickname,
              t.agent_role,
              t.created_at,
              t.updated_at
            from thread_spawn_edges e
            join threads t on t.id = e.child_thread_id
            where e.parent_thread_id = ?
        """
        params: list[Any] = [thread_id]
        if not include_closed:
            sql += " and e.status != ?"
            params.append("closed")
        sql += " order by t.updated_at desc, t.created_at desc"
        rows = connection.execute(sql, params).fetchall()
    finally:
        connection.close()

    now = utc_now()
    agents = []
    for row in rows:
        activity = rollout_activity_snapshot(row["rollout_path"], now=now)
        monitor = infer_thread_monitor(row, now, rollout_activity=activity)
        agents.append(
            {
                "externalId": str(row["child_thread_id"]),
                "name": display_name_for_thread(row),
                "role": str(row["agent_role"] or "default"),
                "lifecycle": monitor["lifecycle"],
                "startedAt": isoformat_z(parse_epochish(row["created_at"])),
                "updatedAt": isoformat_z(parse_epochish(row["updated_at"])),
                "lastCodexActivityAt": monitor["lastCodexActivityAt"],
                "edgeStatus": monitor["edgeStatus"],
                "activityBand": monitor["activityBand"],
                "secondsSinceUpdate": monitor["secondsSinceUpdate"],
                "lifecycleSource": monitor["lifecycleSource"],
                "signalConfidence": monitor["signalConfidence"],
                "statusReason": monitor["statusReason"],
                "activityLabel": monitor.get("activityLabel"),
                "headline": monitor.get("headline"),
                "activityKind": monitor.get("activityKind"),
                "lastUserMessage": monitor.get("lastUserMessage"),
                "lastAgentMessage": monitor.get("lastAgentMessage"),
                "note": monitor.get("headline") or summarize_thread_title(str(row["title"]), fallback="由 Codex 子线程同步"),
                "parentThreadId": thread_id,
            }
        )

    return {
        "threadId": thread_id,
        "threadTitle": resolve_thread_title(
            thread_id,
            str(parent["title"]),
            thread_name_index=thread_name_index,
            fallback=thread_id,
        ),
        "agentCount": len(agents),
        "agents": agents,
    }


def cmd_codex_touch(args: argparse.Namespace) -> int:
    ensure_initialized()
    session = read_json(session_path(), default_session())
    now = utc_now()
    existing = resolve_agent(session, external_id=args.external_id)
    create_if_missing = existing is None and bool(args.name)
    try:
        agent, created = upsert_agent(
            session,
            external_id=args.external_id,
            source="codex",
            name=args.name,
            role=args.role,
            lifecycle=args.lifecycle,
            started_at=parse_dt(args.started_at) if args.started_at else None,
            note=args.note or ("由 codex-touch 新建" if create_if_missing else None),
            now=now,
            create_if_missing=create_if_missing,
        )
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    write_json(session_path(), session)
    if created:
        append_event("agent_started", f"{agent['name']} ({agent['role']}) 已由 codex-touch 接入。")
    recalculate_state(write_back=True)
    print(f"Touched {agent['id']}")
    return 0


def apply_sync_to_session(
    session: dict[str, Any],
    payload_agents: list[dict[str, Any]],
    *,
    now: datetime,
    missing_as: str = "unchanged",
    scope_parent_thread_id: str | None = None,
) -> tuple[int, int]:
    created = 0
    updated = 0
    seen_external_ids: set[str] = set()

    for item in payload_agents:
        seen_external_ids.add(item["externalId"])
        existing = resolve_agent(session, external_id=item["externalId"])
        create_if_missing = existing is None
        extra_fields = {
            "lastCodexActivityAt": item.get("lastCodexActivityAt") or item.get("updatedAt"),
            "codexEdgeStatus": item.get("edgeStatus"),
            "codexActivityBand": item.get("activityBand"),
            "codexSecondsSinceUpdate": item.get("secondsSinceUpdate"),
            "codexLifecycleSource": item.get("lifecycleSource"),
            "codexSignalConfidence": item.get("signalConfidence"),
            "codexStatusReason": item.get("statusReason"),
            "codexActivityLabel": item.get("activityLabel"),
            "codexActivityHeadline": item.get("headline"),
            "codexActivityKind": item.get("activityKind"),
            "codexLastUserMessage": item.get("lastUserMessage"),
            "codexLastAgentMessage": item.get("lastAgentMessage"),
        }
        extra_fields = {key: value for key, value in extra_fields.items() if value is not None}
        upsert_agent(
            session,
            external_id=item["externalId"],
            source="codex",
            name=item.get("name"),
            role=item.get("role") or "default",
            lifecycle=item.get("lifecycle") or "running",
            started_at=parse_dt(item["startedAt"]) if item.get("startedAt") else None,
            note=item.get("note") or "由 codex-sync 刷新",
            parent_thread_id=item.get("parentThreadId"),
            extra_fields=extra_fields,
            now=now,
            create_if_missing=True,
        )
        if create_if_missing:
            created += 1
        else:
            updated += 1

    if missing_as != "unchanged":
        for agent in session.get("agents", []):
            if agent.get("source") != "codex":
                continue
            if scope_parent_thread_id and agent.get("parentThreadId") != scope_parent_thread_id:
                continue
            external_id = agent.get("externalId")
            if not external_id or external_id in seen_external_ids:
                continue
            if missing_as == "waiting" and agent.get("lifecycle") != "waiting":
                agent["lifecycle"] = "waiting"
                agent["updatedAt"] = isoformat_z(now)
                agent["lastEvent"] = "未出现在本次 sync，已自动转为 waiting"
                agent["codexLifecycleSource"] = "missing-from-sync"
                agent["codexActivityBand"] = "cold"
                agent["codexStatusReason"] = "未出现在本次 thread sync，自动转为 waiting。"
            elif missing_as == "done" and agent.get("lifecycle") != "done":
                agent["lifecycle"] = "done"
                agent["updatedAt"] = isoformat_z(now)
                agent["lastEvent"] = "未出现在本次 sync，已自动转为 done"
                agent["codexLifecycleSource"] = "missing-from-sync"
                agent["codexActivityBand"] = "settled"
                agent["codexStatusReason"] = "未出现在本次 thread sync，自动转为 done。"

    return created, updated


def sync_agents_transaction(
    payload_agents: list[dict[str, Any]],
    *,
    missing_as: str = "unchanged",
    scope_parent_thread_id: str | None = None,
    emit_event: bool = True,
) -> dict[str, Any]:
    ensure_initialized()
    session = read_json(session_path(), default_session())
    now = utc_now()
    try:
        created, updated = apply_sync_to_session(
            session,
            payload_agents,
            now=now,
            missing_as=missing_as,
            scope_parent_thread_id=scope_parent_thread_id,
        )
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc

    write_json(session_path(), session)
    if emit_event:
        append_event("codex_sync", f"Codex 同步完成：新增 {created}，更新 {updated}，总计 {len(payload_agents)}。")
    state = recalculate_state(write_back=True)
    return {
        "state": state,
        "created": created,
        "updated": updated,
        "synced": len(payload_agents),
    }


def cmd_codex_sync(args: argparse.Namespace) -> int:
    payload_agents = load_sync_agents(args)
    scope_parent_thread_id = None
    if getattr(args, "from_thread", None):
        scope_parent_thread_id = resolve_thread_selector(args.from_thread)
    result = sync_agents_transaction(
        payload_agents,
        missing_as=args.missing_as,
        scope_parent_thread_id=scope_parent_thread_id,
        emit_event=True,
    )
    print(f"Synced {result['synced']} agents ({result['created']} created, {result['updated']} updated)")
    return 0


def cmd_codex_thread_payload(args: argparse.Namespace) -> int:
    payload = load_thread_payload_agents(
        thread_selector=args.thread,
        include_closed=args.include_closed,
        state_db=Path(args.state_db) if args.state_db else None,
    )
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def sync_current_thread_transaction(
    *,
    thread_selector: str | None = None,
    include_closed: bool = False,
    missing_as: str = "waiting",
    state_db: Path | None = None,
    emit_event: bool = True,
) -> dict[str, Any]:
    selector = thread_selector or "current"
    summary = watch_thread(selector, select=True, state_db=state_db)
    result = sync_watchlist_transaction(
        include_closed=include_closed,
        missing_as=missing_as,
        state_db=state_db,
        emit_event=emit_event,
    )
    selected_state = result["state"]
    selected_agents = [
        agent
        for agent in selected_state.get("visibleAgents", [])
        if agent.get("parentThreadId") == summary["threadId"]
    ]
    result.update(
        {
            "threadId": summary["threadId"],
            "threadTitle": summary["threadTitle"],
            "agentCount": len(selected_agents),
        }
    )
    return result


def sync_watchlist_transaction(
    *,
    include_closed: bool = False,
    missing_as: str = "waiting",
    state_db: Path | None = None,
    emit_event: bool = True,
) -> dict[str, Any]:
    ensure_initialized()
    settings = load_settings()
    watch_ids = normalize_thread_ids(settings.get("watchThreadIds"))
    if not watch_ids:
        binding = try_bind_current_thread()
        if binding is None:
            state = recalculate_state(write_back=True)
            return {
                "state": state,
                "created": 0,
                "updated": 0,
                "synced": 0,
                "watchCount": 0,
                "threadIds": [],
                "skippedThreadIds": [],
                "warnings": [],
            }
        settings = load_settings()
        watch_ids = normalize_thread_ids(settings.get("watchThreadIds"))

    payloads: list[dict[str, Any]] = []
    skipped_threads: list[dict[str, Any]] = []
    for thread_id in watch_ids:
        try:
            payloads.append(
                load_thread_payload_agents(
                    thread_selector=thread_id,
                    include_closed=include_closed,
                    state_db=state_db,
                )
            )
        except SystemExit as exc:
            reason = str(exc) or "线程不可用"
            skipped_threads.append(
                {
                    "threadId": thread_id,
                    "reason": reason,
                    "prune": reason.startswith("Unknown Codex thread id:"),
                }
            )
        except sqlite3.Error as exc:
            skipped_threads.append(
                {
                    "threadId": thread_id,
                    "reason": f"Codex sqlite 读取失败: {exc}",
                    "prune": False,
                }
            )

    retained_error_ids = [item["threadId"] for item in skipped_threads if not item.get("prune")]
    metadata = {payload["threadId"]: {"threadTitle": payload["threadTitle"]} for payload in payloads}
    settings["watchThreadIds"] = [payload["threadId"] for payload in payloads] + retained_error_ids
    settings = reconcile_watch_settings(settings, metadata=metadata, now=utc_now())
    save_settings(settings)

    session = read_json(session_path(), default_session())
    now = utc_now()
    created = 0
    updated = 0
    synced = 0
    for payload in payloads:
        delta_created, delta_updated = apply_sync_to_session(
            session,
            payload["agents"],
            now=now,
            missing_as=missing_as,
            scope_parent_thread_id=payload["threadId"],
        )
        created += delta_created
        updated += delta_updated
        synced += len(payload["agents"])

    write_json(session_path(), session)
    warning_details = [
        {
            "threadId": item["threadId"],
            "threadLabel": thread_reference_label(item["threadId"], settings),
            "reason": summarize_activity_text(item.get("reason"), limit=96) or "线程不可用，已从 watchlist 跳过。",
            "pruned": bool(item.get("prune")),
        }
        for item in skipped_threads
    ]
    if emit_event:
        pruned_warnings = [item for item in warning_details if item.get("pruned")]
        soft_warnings = [item for item in warning_details if not item.get("pruned")]
        if pruned_warnings:
            labels = "、".join(item["threadLabel"] for item in pruned_warnings[:3])
            overflow = len(pruned_warnings) - min(3, len(pruned_warnings))
            more_suffix = f" 等 {len(pruned_warnings)} 个线程" if overflow > 0 else ""
            append_event(
                "watchlist_pruned",
                f"观察列表剔除失效线程：{labels}{more_suffix}。其余市场继续成交。",
                severity="warning",
            )
        if soft_warnings:
            labels = "、".join(item["threadLabel"] for item in soft_warnings[:3])
            overflow = len(soft_warnings) - min(3, len(soft_warnings))
            more_suffix = f" 等 {len(soft_warnings)} 个线程" if overflow > 0 else ""
            append_event(
                "watchlist_skip",
                f"本轮同步暂时跳过线程：{labels}{more_suffix}。watchlist 保留，等待下次轮询。",
                severity="warning",
            )
        append_event(
            "codex_sync",
            f"Codex 观察列表同步完成：线程 {len(payloads)}，新增 {created}，更新 {updated}，总计 {synced}"
            + (f"，另跳过 {len(warning_details)} 个异常线程。" if warning_details else "。"),
        )

    state = recalculate_state(write_back=True)
    synced_at = isoformat_z(utc_now())
    codex_monitor = build_codex_monitor_summary(state)
    codex_monitor["lastSyncAt"] = synced_at
    codex_monitor["healthyWatchCount"] = len(payloads)
    codex_monitor["skippedWatchCount"] = len(warning_details)
    codex_monitor["staleThreadIds"] = [item["threadId"] for item in warning_details]
    codex_monitor["syncWarnings"] = warning_details
    if payloads:
        selected_id = selected_watch_thread_id(settings)
        selected_payload = next((item for item in payloads if item["threadId"] == selected_id), payloads[0])
        codex_monitor["lastThreadId"] = selected_payload["threadId"]
        codex_monitor["lastThreadTitle"] = selected_payload["threadTitle"]
    else:
        codex_monitor["lastThreadId"] = None
        codex_monitor["lastThreadTitle"] = None
    state["codexMonitor"] = codex_monitor
    write_json(session_path(), state)
    return {
        "state": state,
        "created": created,
        "updated": updated,
        "synced": synced,
        "watchCount": len(payloads),
        "threadIds": [payload["threadId"] for payload in payloads],
        "skippedThreadIds": [item["threadId"] for item in warning_details],
        "warnings": warning_details,
    }


class FishExchangeHandler(BaseHTTPRequestHandler):
    def _send_json(self, payload: Any, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_error_json(self, status: int, message: str) -> None:
        self._send_json({"ok": False, "error": message}, status=status)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        body = self.rfile.read(length)
        if not body:
            return {}
        try:
            parsed = json.loads(body.decode("utf-8"))
        except json.JSONDecodeError as exc:
            raise ValueError("Invalid JSON payload") from exc
        if not isinstance(parsed, dict):
            raise ValueError("JSON payload must be an object")
        return parsed

    def _send_file(self, path: Path) -> None:
        if not path.exists() or not path.is_file():
            self.send_error(404, "Not Found")
            return
        mime, _ = mimetypes.guess_type(str(path))
        content = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", f"{mime or 'application/octet-stream'}")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self) -> None:  # noqa: N802
        parsed_url = urlparse(self.path)
        request_path = parsed_url.path
        if request_path == "/api/state":
            self._send_json(recalculate_state(write_back=True))
            return
        if request_path == "/api/thread-search":
            params = parse_qs(parsed_url.query)
            query = str(params.get("q", [""])[0]).strip()
            limit_raw = str(params.get("limit", [THREAD_FINDER_SEARCH_LIMIT])[0]).strip() or str(THREAD_FINDER_SEARCH_LIMIT)
            try:
                limit = int(limit_raw)
            except ValueError:
                limit = THREAD_FINDER_SEARCH_LIMIT
            results = annotate_thread_results(
                search_parent_threads(query, limit=limit),
                load_settings(),
            )
            self._send_json({"ok": True, "query": query, "results": results})
            return
        if request_path == "/api/health":
            self._send_json({"ok": True})
            return
        if request_path == "/" or request_path == "":
            self._send_file(WEB_ROOT / "index.html")
            return
        safe_path = request_path.lstrip("/")
        target = (WEB_ROOT / safe_path).resolve()
        if not str(target).startswith(str(WEB_ROOT.resolve())):
            self.send_error(403, "Forbidden")
            return
        self._send_file(target)

    def do_POST(self) -> None:  # noqa: N802
        endpoint = self.path.split("?", 1)[0]
        try:
            payload = self._read_json_body()
        except ValueError as exc:
            self._send_error_json(400, str(exc))
            return

        try:
            if endpoint == "/api/sync-watchlist":
                include_closed = bool(payload.get("includeClosed", False))
                missing_as = str(payload.get("missingAs", "waiting")).strip() or "waiting"
                state_db_value = str(payload.get("stateDb", "")).strip()
                quiet = bool(payload.get("quiet", False))
                if missing_as not in {"unchanged", "waiting", "done"}:
                    raise ValueError("Invalid missingAs value")
                result = sync_watchlist_transaction(
                    include_closed=include_closed,
                    missing_as=missing_as,
                    state_db=Path(state_db_value) if state_db_value else None,
                    emit_event=not quiet,
                )
                self._send_json({"ok": True, **result})
                return
            if endpoint == "/api/sync-current-thread":
                include_closed = bool(payload.get("includeClosed", False))
                missing_as = str(payload.get("missingAs", "waiting")).strip() or "waiting"
                state_db_value = str(payload.get("stateDb", "")).strip()
                thread_selector = str(payload.get("thread", "")).strip() or None
                quiet = bool(payload.get("quiet", False))
                if missing_as not in {"unchanged", "waiting", "done"}:
                    raise ValueError("Invalid missingAs value")
                result = sync_current_thread_transaction(
                    thread_selector=thread_selector,
                    include_closed=include_closed,
                    missing_as=missing_as,
                    state_db=Path(state_db_value) if state_db_value else None,
                    emit_event=not quiet,
                )
                self._send_json({"ok": True, **result})
                return
            if endpoint == "/api/watch-thread":
                thread_selector = str(payload.get("thread", "current")).strip() or "current"
                select = bool(payload.get("select", True))
                sync_after = bool(payload.get("sync", True))
                state_db_value = str(payload.get("stateDb", "")).strip()
                summary = watch_thread(
                    thread_selector,
                    select=select,
                    state_db=Path(state_db_value) if state_db_value else None,
                )
                state = recalculate_state(write_back=True)
                result: dict[str, Any] = {"summary": summary, "state": state}
                if sync_after:
                    result = sync_watchlist_transaction(
                        include_closed=False,
                        missing_as="waiting",
                        state_db=Path(state_db_value) if state_db_value else None,
                        emit_event=False,
                    )
                    result["summary"] = summary
                self._send_json({"ok": True, **result})
                return
            if endpoint == "/api/unwatch-thread":
                thread_id = str(payload.get("threadId", "")).strip()
                if not thread_id:
                    raise ValueError("Missing threadId")
                state_db_value = str(payload.get("stateDb", "")).strip()
                result = unwatch_thread(
                    thread_id,
                    state_db=Path(state_db_value) if state_db_value else None,
                )
                state = recalculate_state(write_back=True)
                self._send_json({"ok": True, **result, "state": state})
                return
            if endpoint == "/api/select-thread":
                thread_id = str(payload.get("threadId", "")).strip()
                if not thread_id:
                    raise ValueError("Missing threadId")
                state_db_value = str(payload.get("stateDb", "")).strip()
                result = select_watch_thread(
                    thread_id,
                    state_db=Path(state_db_value) if state_db_value else None,
                )
                state = recalculate_state(write_back=True)
                self._send_json({"ok": True, **result, "state": state})
                return
            if endpoint == "/api/open-position":
                asset = str(payload.get("asset", "")).strip()
                style = str(payload.get("style", "maker")).strip() or "maker"
                position_id, session = open_position_transaction(asset, style, reason="dashboard open")
                self._send_json({"ok": True, "positionId": position_id, "state": session})
                return
            if endpoint == "/api/close-position":
                position_id = str(payload.get("id", "")).strip()
                if not position_id:
                    raise ValueError("Missing position id")
                reason = str(payload.get("reason", "dashboard close")).strip() or "dashboard close"
                session = close_position_transaction(position_id, reason)
                self._send_json({"ok": True, "positionId": position_id, "state": session})
                return
        except ValueError as exc:
            self._send_error_json(400, str(exc))
            return
        except SystemExit as exc:
            self._send_error_json(400, str(exc))
            return

        self._send_error_json(404, "Unknown API endpoint")

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A003
        return


def cmd_serve(args: argparse.Namespace) -> int:
    ensure_initialized()
    server = ThreadingHTTPServer((args.host, args.port), FishExchangeHandler)
    print(f"Fish Exchange dashboard running at http://{args.host}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def desktop_env() -> dict[str, str]:
    env = os.environ.copy()
    cargo_bin = Path.home() / ".cargo" / "bin"
    current_path = env.get("PATH", "")
    if cargo_bin.exists():
        parts = current_path.split(os.pathsep) if current_path else []
        if str(cargo_bin) not in parts:
            env["PATH"] = f"{cargo_bin}{os.pathsep}{current_path}" if current_path else str(cargo_bin)
    return env


def desktop_pid() -> int | None:
    record = read_json(desktop_pid_path(), {})
    if not isinstance(record, dict):
        return None
    value = record.get("pid")
    if value is None:
        return None
    try:
        pid = int(value)
    except (TypeError, ValueError):
        return None
    return pid if pid > 0 else None


def process_is_running(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def desktop_process_records() -> list[dict[str, Any]]:
    result = subprocess.run(
        ["ps", "-axo", "pid=,ppid=,pgid=,command="],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return []

    desktop_root = str(DESKTOP_ROOT)
    records: list[dict[str, Any]] = []
    for raw_line in result.stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split(None, 3)
        if len(parts) < 4:
            continue
        try:
            pid = int(parts[0])
            ppid = int(parts[1])
            pgid = int(parts[2])
        except ValueError:
            continue
        command = parts[3]
        if pid == os.getpid():
            continue
        normalized_command = command.strip()
        if "fish_exchange_desktop" in normalized_command:
            if desktop_root not in normalized_command and not normalized_command.endswith("target/debug/fish_exchange_desktop"):
                continue
            kind = "desktop-binary"
        elif desktop_root in normalized_command and "node " in normalized_command and "tauri dev" in normalized_command:
            kind = "dev-wrapper"
        else:
            continue
        records.append(
            {
                "pid": pid,
                "ppid": ppid,
                "pgid": pgid,
                "kind": kind,
                "command": normalized_command,
            }
        )
    return sorted(records, key=lambda item: item["pid"], reverse=True)


def desktop_binary_records(records: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    source = records if records is not None else desktop_process_records()
    return [item for item in source if item.get("kind") == "desktop-binary"]


def preferred_desktop_app_pid(
    records: list[dict[str, Any]] | None = None,
    launcher_pid: int | None = None,
) -> int | None:
    source = records if records is not None else desktop_process_records()
    binaries = desktop_binary_records(source)
    if not binaries:
        return launcher_pid if process_is_running(launcher_pid) else None
    if launcher_pid:
        for record in binaries:
            if record["ppid"] == launcher_pid or record["pgid"] == launcher_pid:
                return record["pid"]
    return binaries[0]["pid"]


def activate_desktop_process(pid: int | None) -> str | None:
    if not process_is_running(pid):
        return None
    script = f"""
tell application "System Events"
  repeat with p in every process
    try
      if unix id of p is {int(pid)} then
        set frontmost of p to true
        return name of p
      end if
    end try
  end repeat
end tell
"""
    result = subprocess.run(
        ["osascript"],
        input=script,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return None
    name = result.stdout.strip()
    return name or None


def signal_desktop_pid(pid: int, sig: signal.Signals) -> bool:
    if not process_is_running(pid):
        return False
    try:
        pgid = os.getpgid(pid)
    except ProcessLookupError:
        return False
    try:
        if pgid == pid:
            os.killpg(pgid, sig)
        else:
            os.kill(pid, sig)
    except ProcessLookupError:
        return False
    return True


def ensure_desktop_runtime() -> tuple[str, dict[str, str]]:
    package_json = DESKTOP_ROOT / "package.json"
    if not package_json.exists():
        raise SystemExit(f"Fish Exchange desktop shell not found: {package_json}")
    env = desktop_env()
    npm = shutil.which("npm", path=env.get("PATH"))
    if not npm:
        raise SystemExit("npm was not found in PATH. Install Node.js before launching Fish Exchange Desktop.")
    return npm, env


def cmd_desktop_open(args: argparse.Namespace) -> int:
    ensure_initialized()
    binding = try_bind_current_thread()
    pid = desktop_pid()
    records = desktop_process_records()
    running_managed = process_is_running(pid)
    detected_pid = preferred_desktop_app_pid(records, launcher_pid=pid)
    if running_managed or detected_pid:
        active_pid = detected_pid or pid
        focused = activate_desktop_process(active_pid)
        print(f"Fish Exchange Desktop already running (pid {active_pid})")
        if focused:
            print(f"Focused window: {focused}")
        app_count = len(desktop_binary_records(records))
        if app_count > 1:
            print(f"Detected {app_count} desktop app instances; reusing the newest one.")
        if binding:
            print(f"Bound thread: {binding['threadTitle']} ({binding['threadId']})")
        print(f"Log: {desktop_log_path()}")
        return 0

    npm, env = ensure_desktop_runtime()
    command = [npm, "run", "tauri:dev"]
    if args.foreground:
        return subprocess.run(command, cwd=DESKTOP_ROOT, env=env, check=False).returncode

    log_path = desktop_log_path()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("ab") as handle:
        handle.write(f"\n[{isoformat_z(utc_now())}] Launching Fish Exchange Desktop\n".encode("utf-8"))
        process = subprocess.Popen(
            command,
            cwd=DESKTOP_ROOT,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=handle,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )

    time.sleep(2)
    exit_code = process.poll()
    if exit_code is not None:
        tail = log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-20:]
        raise SystemExit(
            "Fish Exchange Desktop failed to start.\n"
            + "\n".join(tail)
        )

    write_json(
        desktop_pid_path(),
        {
            "pid": process.pid,
            "startedAt": isoformat_z(utc_now()),
            "log": str(log_path),
        },
    )
    time.sleep(1)
    launched_records = desktop_process_records()
    activate_desktop_process(preferred_desktop_app_pid(launched_records, launcher_pid=process.pid))
    print(f"Fish Exchange Desktop launching in background (pid {process.pid})")
    if binding:
        print(f"Bound thread: {binding['threadTitle']} ({binding['threadId']})")
    print(f"Log: {log_path}")
    return 0


def cmd_desktop_status(args: argparse.Namespace) -> int:
    ensure_initialized()
    pid = desktop_pid()
    records = desktop_process_records()
    app_records = desktop_binary_records(records)
    running = process_is_running(pid) or bool(app_records)
    settings = load_settings()
    print("Fish Exchange Desktop: RUNNING" if running else "Fish Exchange Desktop: STOPPED")
    if pid:
        print(f"Managed PID: {pid}")
    if app_records:
        print(
            "App instances: "
            + ", ".join(str(record["pid"]) for record in app_records)
        )
    watch_ids = normalize_thread_ids(settings.get("watchThreadIds"))
    bound_thread_id = str(settings.get("boundThreadId") or "").strip()
    bound_thread_title = str(settings.get("boundThreadTitle") or "").strip()
    print(f"Watchlist: {len(watch_ids)} thread(s)")
    if bound_thread_id:
        print(f"Selected thread: {bound_thread_title or bound_thread_id} ({bound_thread_id})")
    print(f"Log: {desktop_log_path()}")
    return 0 if running else 1


def cmd_desktop_stop(args: argparse.Namespace) -> int:
    pid = desktop_pid()
    records = desktop_process_records()
    targets: list[dict[str, Any]] = []
    seen_pids: set[int] = set()
    if process_is_running(pid):
        targets.append({"pid": pid, "kind": "managed"})
        seen_pids.add(pid)
    for record in records:
        record_pid = int(record["pid"])
        if record_pid in seen_pids:
            continue
        targets.append(record)
        seen_pids.add(record_pid)

    if not targets:
        desktop_pid_path().unlink(missing_ok=True)
        print("Fish Exchange Desktop is not running.")
        return 0

    targets.sort(key=lambda item: 0 if item.get("kind") in {"managed", "dev-wrapper"} else 1)
    for target in targets:
        signal_desktop_pid(int(target["pid"]), signal.SIGTERM)

    deadline = time.time() + 2.0
    while time.time() < deadline:
        if not any(process_is_running(int(target["pid"])) for target in targets):
            break
        time.sleep(0.1)

    for target in targets:
        target_pid = int(target["pid"])
        if process_is_running(target_pid):
            signal_desktop_pid(target_pid, signal.SIGKILL)

    desktop_pid_path().unlink(missing_ok=True)
    print(f"Stopped Fish Exchange Desktop ({len(targets)} process(es))")
    return 0


def cmd_desktop_build(args: argparse.Namespace) -> int:
    ensure_initialized()
    binding = try_bind_current_thread() if args.open else None
    npm, env = ensure_desktop_runtime()
    command = [npm, "exec", "tauri", "--", "build", "-b", "app", "--no-sign"]

    log_path = desktop_build_log_path()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    started_at = isoformat_z(utc_now())
    log_path.write_text(f"[{started_at}] Building Fish Exchange desktop bundle\n", encoding="utf-8")

    with log_path.open("ab") as handle:
        result = subprocess.run(
            command,
            cwd=DESKTOP_ROOT,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=handle,
            stderr=subprocess.STDOUT,
            check=False,
        )

    if result.returncode != 0:
        tail = log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-40:]
        raise SystemExit(
            "Fish Exchange desktop build failed.\n"
            + "\n".join(tail)
        )

    app_path = desktop_bundle_app_path()
    binary_path = desktop_release_binary_path()
    if not app_path.exists():
        raise SystemExit(f"Desktop build finished but app bundle was not found: {app_path}")

    print(f"Built Fish Exchange.app at {app_path}")
    print(f"Release binary: {binary_path}")
    print(f"Build log: {log_path}")

    if args.open:
        subprocess.run(["open", str(app_path)], check=False)
        if binding:
            print(f"Bound thread: {binding['threadTitle']} ({binding['threadId']})")
        print("Opened Fish Exchange.app")

    return 0


def cmd_watch_thread(args: argparse.Namespace) -> int:
    summary = watch_thread(
        args.thread,
        select=not args.keep_selection,
        state_db=Path(args.state_db) if args.state_db else None,
    )
    print(f"Watching thread: {summary['threadTitle']} ({summary['threadId']})")
    if args.sync:
        result = sync_watchlist_transaction(
            include_closed=args.include_closed,
            missing_as=args.missing_as,
            state_db=Path(args.state_db) if args.state_db else None,
            emit_event=True,
        )
        suffix = f", warnings {len(result['warnings'])}" if result.get("warnings") else ""
        print(f"Synced watchlist: {result['watchCount']} threads, {result['synced']} agents{suffix}")
    return 0


def cmd_unwatch_thread(args: argparse.Namespace) -> int:
    result = unwatch_thread(
        args.thread_id,
        state_db=Path(args.state_db) if args.state_db else None,
    )
    state = recalculate_state(write_back=True)
    print(f"Removed thread: {args.thread_id}")
    print(f"Watchlist size: {len(result['watchThreadIds'])}")
    if state.get("codexMonitor", {}).get("selectedThreadId"):
        print(f"Selected thread: {state['codexMonitor']['selectedThreadId']}")
    return 0


def cmd_select_thread(args: argparse.Namespace) -> int:
    result = select_watch_thread(
        args.thread_id,
        state_db=Path(args.state_db) if args.state_db else None,
    )
    state = recalculate_state(write_back=True)
    print(f"Selected thread: {result['selectedThreadTitle'] or result['selectedThreadId']}")
    print(f"Visible agents: {len(state.get('visibleAgents', []))}")
    return 0


def cmd_sync_watchlist(args: argparse.Namespace) -> int:
    result = sync_watchlist_transaction(
        include_closed=args.include_closed,
        missing_as=args.missing_as,
        state_db=Path(args.state_db) if args.state_db else None,
        emit_event=True,
    )
    suffix = f", warnings {len(result['warnings'])}" if result.get("warnings") else ""
    print(f"Synced watchlist: {result['watchCount']} threads, {result['synced']} agents{suffix}")
    return 0


def cmd_watchlist_status(args: argparse.Namespace) -> int:
    state = recalculate_state(write_back=True)
    monitor = state.get("codexMonitor", {})
    print("Fish Exchange Watchlist")
    print(f"Selected: {monitor.get('selectedThreadTitle') or monitor.get('selectedThreadId') or '-'}")
    for thread in monitor.get("threads", []):
        market = thread.get("market", {}) if isinstance(thread.get("market"), dict) else {}
        state_label = str(thread.get("threadState") or "idle").upper()
        heat_label = str(thread.get("heat") or "IDLE").upper()
        print(
            f"- {thread['threadTitle']} ({thread['threadId']}) "
            f"[{state_label}/{heat_label}] "
            f"run={thread['runningCount']} wait={thread['waitingCount']} done={thread['doneCount']} "
            f"L={market.get('liquidity', 0)} V={market.get('volatility', 0)} I={market.get('interruptRisk', 0)}"
        )
    warnings = monitor.get("syncWarnings", [])
    if warnings:
        print("Warnings:")
        for item in warnings:
            print(f"- {item.get('threadLabel') or item.get('threadId')}: {item.get('reason')}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Fish Exchange local runtime")
    subparsers = parser.add_subparsers(dest="command", required=True)

    init = subparsers.add_parser("init", help="initialize local Fish Exchange state")
    init.add_argument("--demo", action="store_true", help="seed a demo market")
    init.set_defaults(func=cmd_init)

    serve = subparsers.add_parser("serve", help="serve the local dashboard")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8765)
    serve.set_defaults(func=cmd_serve)

    desktop_open = subparsers.add_parser("desktop-open", help="launch the Tauri desktop shell")
    desktop_open.add_argument(
        "--foreground",
        action="store_true",
        help="run the desktop shell in the current terminal instead of the background",
    )
    desktop_open.set_defaults(func=cmd_desktop_open)

    desktop_status = subparsers.add_parser("desktop-status", help="show the Tauri desktop shell status")
    desktop_status.set_defaults(func=cmd_desktop_status)

    desktop_stop = subparsers.add_parser("desktop-stop", help="stop the Tauri desktop shell")
    desktop_stop.set_defaults(func=cmd_desktop_stop)

    desktop_build = subparsers.add_parser("desktop-build", help="build a signed-skipped macOS app bundle for Fish Exchange")
    desktop_build.add_argument(
        "--open",
        action="store_true",
        help="open the built Fish Exchange.app after a successful build",
    )
    desktop_build.set_defaults(func=cmd_desktop_build)

    watch_thread_cmd = subparsers.add_parser("watch-thread", help="add a Codex thread to the watchlist")
    watch_thread_cmd.add_argument("--thread", default="current", help="thread id, or 'current' / 'latest'")
    watch_thread_cmd.add_argument("--keep-selection", action="store_true", help="keep the current selected thread")
    watch_thread_cmd.add_argument("--sync", action="store_true", help="sync the full watchlist after adding")
    watch_thread_cmd.add_argument("--include-closed", action="store_true", help="include closed child threads during sync")
    watch_thread_cmd.add_argument("--state-db", help="path to Codex state sqlite db")
    watch_thread_cmd.add_argument(
        "--missing-as",
        choices=["unchanged", "waiting", "done"],
        default="waiting",
        help="how to treat known agents missing from synced thread payloads",
    )
    watch_thread_cmd.set_defaults(func=cmd_watch_thread)

    unwatch_thread_cmd = subparsers.add_parser("unwatch-thread", help="remove a Codex thread from the watchlist")
    unwatch_thread_cmd.add_argument("--thread-id", required=True)
    unwatch_thread_cmd.add_argument("--state-db", help="path to Codex state sqlite db")
    unwatch_thread_cmd.set_defaults(func=cmd_unwatch_thread)

    select_thread_cmd = subparsers.add_parser("select-thread", help="select which watched thread is the primary market")
    select_thread_cmd.add_argument("--thread-id", required=True)
    select_thread_cmd.add_argument("--state-db", help="path to Codex state sqlite db")
    select_thread_cmd.set_defaults(func=cmd_select_thread)

    sync_watchlist_cmd = subparsers.add_parser("sync-watchlist", help="sync every watched thread into Fish Exchange")
    sync_watchlist_cmd.add_argument("--include-closed", action="store_true", help="include closed child threads as done")
    sync_watchlist_cmd.add_argument("--state-db", help="path to Codex state sqlite db")
    sync_watchlist_cmd.add_argument(
        "--missing-as",
        choices=["unchanged", "waiting", "done"],
        default="waiting",
        help="how to treat known agents missing from synced thread payloads",
    )
    sync_watchlist_cmd.set_defaults(func=cmd_sync_watchlist)

    watchlist_status_cmd = subparsers.add_parser("watchlist-status", help="show the current Fish Exchange watchlist")
    watchlist_status_cmd.set_defaults(func=cmd_watchlist_status)

    add_agent = subparsers.add_parser("add-agent", help="register a new agent")
    add_agent.add_argument("--id")
    add_agent.add_argument("--external-id")
    add_agent.add_argument("--source", choices=["manual", "codex"], default="manual")
    add_agent.add_argument("--name", required=True)
    add_agent.add_argument("--role", choices=["explorer", "worker", "reviewer", "default"], default="default")
    add_agent.add_argument("--lifecycle", choices=["running", "waiting", "done"], default="running")
    add_agent.add_argument("--started-at", help="ISO-8601 timestamp; defaults to now")
    add_agent.add_argument("--note")
    add_agent.set_defaults(func=cmd_add_agent)

    set_agent = subparsers.add_parser("set-agent", help="update an existing agent")
    set_agent.add_argument("--id")
    set_agent.add_argument("--external-id")
    set_agent.add_argument("--name")
    set_agent.add_argument("--role", choices=["explorer", "worker", "reviewer", "default"])
    set_agent.add_argument("--lifecycle", choices=["running", "waiting", "done"])
    set_agent.add_argument("--source", choices=["manual", "codex"])
    set_agent.add_argument("--started-at")
    set_agent.add_argument("--note")
    set_agent.set_defaults(func=cmd_set_agent)

    complete_agent = subparsers.add_parser("complete-agent", help="mark an agent as done")
    complete_agent.add_argument("--id")
    complete_agent.add_argument("--external-id")
    complete_agent.set_defaults(func=cmd_complete_agent)

    list_agents = subparsers.add_parser("list-agents", help="list registered agents")
    list_agents.set_defaults(func=cmd_list_agents)

    open_position = subparsers.add_parser("open-position", help="open a fishy position")
    open_position.add_argument("--asset", required=True, choices=sorted(ASSETS.keys()))
    open_position.add_argument("--style", default="maker")
    open_position.set_defaults(func=cmd_open_position)

    close_position = subparsers.add_parser("close-position", help="close an open position")
    close_position.add_argument("--id", required=True)
    close_position.add_argument("--reason", default="manual")
    close_position.set_defaults(func=cmd_close_position)

    snapshot = subparsers.add_parser("snapshot", help="print the latest state snapshot")
    snapshot.set_defaults(func=cmd_snapshot)

    status = subparsers.add_parser("status", help="print a concise market brief")
    status.set_defaults(func=cmd_status)

    codex_start = subparsers.add_parser("codex-start", help="register a running spawn_agent result")
    codex_start.add_argument("--external-id", required=True)
    codex_start.add_argument("--name", required=True)
    codex_start.add_argument("--role", choices=["explorer", "worker", "reviewer", "default"], default="worker")
    codex_start.add_argument("--started-at")
    codex_start.add_argument("--note")
    codex_start.set_defaults(func=cmd_codex_start)

    codex_wait = subparsers.add_parser("codex-wait", help="mark a Codex agent as waiting")
    codex_wait.add_argument("--external-id", required=True)
    codex_wait.add_argument("--note")
    codex_wait.set_defaults(func=cmd_codex_wait)

    codex_done = subparsers.add_parser("codex-done", help="mark a Codex agent as completed")
    codex_done.add_argument("--external-id", required=True)
    codex_done.set_defaults(func=cmd_codex_done)

    codex_touch = subparsers.add_parser("codex-touch", help="refresh a Codex agent note or lightweight status")
    codex_touch.add_argument("--external-id", required=True)
    codex_touch.add_argument("--name")
    codex_touch.add_argument("--role", choices=["explorer", "worker", "reviewer", "default"])
    codex_touch.add_argument("--lifecycle", choices=["running", "waiting", "done"])
    codex_touch.add_argument("--started-at")
    codex_touch.add_argument("--note")
    codex_touch.set_defaults(func=cmd_codex_touch)

    codex_sync = subparsers.add_parser("codex-sync", help="bulk sync Codex agents from JSON payload")
    codex_sync.add_argument("--file", help="path to JSON file; omit to read from stdin")
    codex_sync.add_argument(
        "--from-thread",
        help="load agent payload directly from a Codex thread id, or use 'current' / 'latest'",
    )
    codex_sync.add_argument(
        "--include-closed",
        action="store_true",
        help="when used with --from-thread, include closed child threads as done agents",
    )
    codex_sync.add_argument(
        "--state-db",
        help="path to Codex state sqlite db; defaults to $CODEX_HOME/state_5.sqlite",
    )
    codex_sync.add_argument(
        "--missing-as",
        choices=["unchanged", "waiting", "done"],
        default="unchanged",
        help="how to treat existing Codex agents that are absent from the payload",
    )
    codex_sync.set_defaults(func=cmd_codex_sync)

    codex_thread_payload = subparsers.add_parser(
        "codex-thread-payload",
        help="emit a codex-sync-compatible JSON payload from local Codex thread spawn data",
    )
    codex_thread_payload.add_argument(
        "--thread",
        default="current",
        help="Codex thread id, or 'current' / 'latest' (default: current)",
    )
    codex_thread_payload.add_argument(
        "--include-closed",
        action="store_true",
        help="include closed child threads as done agents",
    )
    codex_thread_payload.add_argument(
        "--state-db",
        help="path to Codex state sqlite db; defaults to $CODEX_HOME/state_5.sqlite",
    )
    codex_thread_payload.set_defaults(func=cmd_codex_thread_payload)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
