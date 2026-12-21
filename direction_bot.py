"""DIRECTION: independent Kraken Futures trend/stage monitor and Telegram UI."""
from __future__ import annotations
from concurrent.futures import ThreadPoolExecutor, as_completed

import base64
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

import requests

from nexus.market_data import KrakenPublicClient
from nexus.btc_regime import _classify_timeframe, analyze_btc_market_regime
from nexus.nexus_direction_core import analyze_asset, classify_asset_timeframe
from nexus.telegram_charts import fetch_direction_charts
from nexus.report_indicators import build_extended_report

KRAKEN_TICKERS = "https://futures.kraken.com/derivatives/api/v3/tickers"
GITHUB_API = "https://api.github.com"
STATE_PATH = "data/direction_state.json"
SCAN_STATE_PATH = "data/direction_scan_state.json"
LATEST_SNAPSHOT_PATH = "data/direction_latest_snapshot.json"
LISTENER_WORKFLOW = "direction-listener.yml"
LISTENER_WINDOW_SECONDS = 5 * 60 * 60 + 40 * 60
LONG_POLL_SECONDS = 15
TELEGRAM_API = "https://api.telegram.org"
TIMEFRAMES = {"1h": ("1h", 3600, 800)}
TEHRAN = ZoneInfo("Asia/Tehran")
HTTP = requests.Session()


def env_required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"GitHub Actions secret/environment is missing: {name}")
    return value


def telegram(method: str, payload: dict[str, Any] | None = None, files: dict | None = None) -> Any:
    token = env_required("TELEGRAM_BOT_TOKEN")
    response = requests.post(
        f"{TELEGRAM_API}/bot{token}/{method}",
        data=payload or {},
        files=files,
        timeout=45,
    )
    response.raise_for_status()
    body = response.json()
    if not body.get("ok"):
        raise RuntimeError(f"Telegram {method} failed: {body.get('description', 'unknown error')}")
    return body.get("result")


def send_message(text: str, reply_markup: dict | None = None) -> None:
    payload: dict[str, Any] = {"chat_id": env_required("TELEGRAM_CHAT_ID"), "text": text}
    if reply_markup is not None:
        payload["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)
    telegram("sendMessage", payload)


def send_photo(symbol: str, timeframe: str, image_bytes: bytes) -> None:
    caption = f"{symbol} | {timeframe.upper()} | 100 کندل بسته‌شده | NEXUS FUTURES"
    telegram(
        "sendPhoto",
        {"chat_id": env_required("TELEGRAM_CHAT_ID"), "caption": caption},
        {"photo": (f"{symbol}_{timeframe}.png", image_bytes, "image/png")},
    )


def github_headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {env_required('GITHUB_TOKEN')}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def read_state() -> tuple[dict[str, Any], str | None]:
    repository = env_required("GITHUB_REPOSITORY")
    response = HTTP.get(
        f"{GITHUB_API}/repos/{repository}/contents/{STATE_PATH}",
        headers=github_headers(),
        timeout=30,
    )
    if response.status_code == 404:
        return {
            "selected_symbols": [],
            "selected_timeframes": {},
            "recent_symbols": [],
            "last_state": {},
            "telegram_offset": 0,
            "pending": None,
        }, None
    response.raise_for_status()
    item = response.json()
    decoded = base64.b64decode(item["content"]).decode("utf-8")
    state = json.loads(decoded)
    state.setdefault("selected_symbols", [])
    state.setdefault("selected_timeframes", {})
    state.setdefault("asset_enabled", {})
    legacy_timeframe = state.pop("timeframe", None)
    for symbol in state["selected_symbols"]:
        state["selected_timeframes"][symbol] = "1h"
    state.setdefault("recent_symbols", [])
    state.setdefault("last_state", {})
    state.setdefault("telegram_offset", 0)
    state.setdefault("pending", None)
    return state, item.get("sha")


def write_state(state: dict[str, Any]) -> None:
    repository = env_required("GITHUB_REPOSITORY")
    url = f"{GITHUB_API}/repos/{repository}/contents/{STATE_PATH}"
    current = HTTP.get(url, headers=github_headers(), timeout=30)
    sha = current.json().get("sha") if current.status_code == 200 else None
    if current.status_code not in (200, 404):
        current.raise_for_status()
    content = base64.b64encode(
        (json.dumps(state, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    ).decode("ascii")
    payload: dict[str, Any] = {
        "message": "DIRECTION: persist Telegram selections and trend state",
        "content": content,
        "branch": "main",
    }
    if sha:
        payload["sha"] = sha
    response = HTTP.put(url, headers=github_headers(), json=payload, timeout=30)
    response.raise_for_status()


def read_scan_state() -> dict[str, Any]:
    repository = env_required("GITHUB_REPOSITORY")
    response = HTTP.get(f"{GITHUB_API}/repos/{repository}/contents/{SCAN_STATE_PATH}", headers=github_headers(), timeout=30)
    if response.status_code == 404:
        return {"last_state": {}}
    response.raise_for_status()
    state = json.loads(base64.b64decode(response.json()["content"]).decode("utf-8"))
    state.setdefault("last_state", {})
    return state


def write_scan_state(state: dict[str, Any]) -> None:
    repository = env_required("GITHUB_REPOSITORY")
    url = f"{GITHUB_API}/repos/{repository}/contents/{SCAN_STATE_PATH}"
    current = HTTP.get(url, headers=github_headers(), timeout=30)
    sha = current.json().get("sha") if current.status_code == 200 else None
    if current.status_code not in (200, 404):
        current.raise_for_status()
    content = base64.b64encode((json.dumps(state, ensure_ascii=False, indent=2) + "\n").encode("utf-8")).decode("ascii")
    payload: dict[str, Any] = {"message": "DIRECTION: persist independent scan state", "content": content, "branch": "main"}
    if sha:
        payload["sha"] = sha
    response = HTTP.put(url, headers=github_headers(), json=payload, timeout=30)
    response.raise_for_status()


def read_latest_snapshot() -> dict[str, Any] | None:
    repository = env_required("GITHUB_REPOSITORY")
    response = HTTP.get(
        f"{GITHUB_API}/repos/{repository}/contents/{LATEST_SNAPSHOT_PATH}",
        headers=github_headers(),
        timeout=30,
    )
    if response.status_code == 404:
        return None
    response.raise_for_status()
    item = response.json()
    encoded = "".join(str(item.get("content") or "").split())
    if not encoded and item.get("sha"):
        blob = HTTP.get(
            f"{GITHUB_API}/repos/{repository}/git/blobs/{item['sha']}",
            headers=github_headers(),
            timeout=30,
        )
        blob.raise_for_status()
        encoded = "".join(str(blob.json().get("content") or "").split())
    if not encoded:
        raise RuntimeError("آخرین snapshot گزارش DIRECTION خالی است.")
    return json.loads(base64.b64decode(encoded).decode("utf-8"))


def write_latest_snapshot(snapshot: dict[str, Any]) -> None:
    repository = env_required("GITHUB_REPOSITORY")
    url = f"{GITHUB_API}/repos/{repository}/contents/{LATEST_SNAPSHOT_PATH}"
    current = HTTP.get(url, headers=github_headers(), timeout=30)
    sha = current.json().get("sha") if current.status_code == 200 else None
    if current.status_code not in (200, 404):
        current.raise_for_status()
    content = base64.b64encode(
        (json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    ).decode("ascii")
    payload: dict[str, Any] = {
        "message": "DIRECTION: publish latest complete per-cycle status snapshot",
        "content": content,
        "branch": "main",
    }
    if sha:
        payload["sha"] = sha
    response = HTTP.put(url, headers=github_headers(), json=payload, timeout=30)
    response.raise_for_status()


def send_report_chunks(report: str) -> None:
    remaining = report
    while len(remaining) > 3800:
        split = remaining.rfind("\n\n", 0, 3800)
        if split < 1000:
            split = remaining.rfind("\n", 0, 3800)
        if split < 1:
            split = 3800
        send_message(remaining[:split])
        remaining = remaining[split:].lstrip()
    if remaining:
        send_message(remaining)


def main_menu_keyboard(state: dict[str, Any]) -> dict[str, Any]:
    symbols = list(dict.fromkeys(str(item).upper() for item in state.get("selected_symbols", []) if item))
    enabled = state.get("asset_enabled") or {}
    rows = [
        [{"text": "📊 گزارش وضعیت فعلی ارزهای فعال", "callback_data": "report_current"}],
        [{"text": "🗑 حذف ارز از فهرست پایش", "callback_data": "remove_start"}],
    ]
    # One persistent toggle button per selected asset, placed below the main controls.
    for symbol in symbols:
        is_enabled = enabled.get(symbol, True)
        marker = "🟩" if is_enabled else "🟥"
        rows.append([{"text": f"{marker} {symbol}", "callback_data": f"toggle_asset:{symbol}"}])
    # Asset selection is always the final row, after all per-asset toggles.
    rows.append([{"text": "🪙 انتخاب ارز از Kraken Futures", "callback_data": "asset_start"}])
    return {"inline_keyboard": rows}


def main_menu(state: dict[str, Any]) -> dict[str, Any]:
    symbols = state.get("selected_symbols") or []
    timeframes = state.get("selected_timeframes") or {}
    enabled = state.get("asset_enabled") or {}
    summary = "\n".join(
        f"{'🟩' if enabled.get(symbol, True) else '🟥'} {symbol} — { {'1h':'۱ ساعته','4h':'۴ ساعته','1d':'۱ روزه'}.get(timeframes.get(symbol), 'تایم‌فریم تعیین نشده') }"
        for symbol in symbols
    ) if symbols else "هنوز ارزی انتخاب نشده"
    send_message(
        f"‏DIRECTION | پایش روند و مرحله\nارزها و تایم‌فریم مستقل هرکدام:\n{summary}\n\nدکمه سبز: اسکن و گزارش فعال؛ دکمه قرمز: متوقف.",
        main_menu_keyboard(state),
    )
    return state


def edit_main_menu_keyboard(callback: dict[str, Any], state: dict[str, Any]) -> None:
    message = callback.get("message") or {}
    chat = message.get("chat") or {}
    message_id = message.get("message_id")
    chat_id = chat.get("id")
    if message_id is None or chat_id is None:
        return
    telegram("editMessageReplyMarkup", {
        "chat_id": str(chat_id),
        "message_id": str(message_id),
        "reply_markup": json.dumps(main_menu_keyboard(state), ensure_ascii=False),
    })


def inline_remove_symbols(state: dict[str, Any]) -> dict[str, Any]:
    symbols = list(dict.fromkeys(str(item).upper() for item in state.get("selected_symbols", []) if item))
    keyboard = [[{"text": f"❌ {symbol}", "callback_data": f"remove_symbol:{symbol}"}] for symbol in symbols]
    keyboard.append([{"text": "↩️ بازگشت", "callback_data": "remove_cancel"}])
    return {"inline_keyboard": keyboard}


def remove_selected_symbol(state: dict[str, Any], symbol: str) -> bool:
    target = str(symbol or "").upper()
    selected = state.setdefault("selected_symbols", [])
    if target not in selected:
        return False
    state["selected_symbols"] = [item for item in selected if item != target]
    state.setdefault("selected_timeframes", {}).pop(target, None)
    state.setdefault("asset_enabled", {}).pop(target, None)
    # Remove stale comparison state so re-adding the asset produces a fresh baseline.
    state.get("last_state", {}).pop(target, None)
    if (state.get("pending") or {}).get("action") in ("confirm_asset", "waiting_asset"):
        state["pending"] = None
    return True


def fetch_futures_contracts() -> list[dict[str, Any]]:
    response = HTTP.get(KRAKEN_TICKERS, timeout=30)
    response.raise_for_status()
    payload = response.json()
    if payload.get("result") == "error" or payload.get("error"):
        raise RuntimeError(f"Kraken Futures ticker error: {payload.get('error')}")
    rows = payload.get("tickers") or []
    return [
        row for row in rows
        if str(row.get("symbol", "")).upper().startswith("PF_")
        and row.get("tag") == "perpetual"
        and not row.get("suspended", False)
        and not row.get("isUnderlyingMarketClosed", False)
    ]


def _normalized_pair(value: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", value.upper())


def resolve_contract(user_input: str, contracts: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Resolve only a currently listed Kraken PF perpetual; never invent a quote conversion."""
    query = user_input.strip().upper()
    if not query:
        return None
    norm = _normalized_pair(query)
    exact = []
    base_only = []
    for row in contracts:
        symbol = str(row.get("symbol", "")).upper()
        pair = str(row.get("pair", "")).upper()
        pair_norm = _normalized_pair(pair)
        base = pair.split(":", 1)[0].strip() if ":" in pair else ""
        if query == symbol or norm == _normalized_pair(symbol) or norm == pair_norm:
            exact.append(row)
        elif base and query == base:
            base_only.append(row)
    if len(exact) == 1:
        return exact[0]
    if len(base_only) == 1:
        return base_only[0]
    return None


def contract_label(row: dict[str, Any]) -> str:
    return f"{row.get('symbol')}  ({row.get('pair', 'pair نامشخص')})"


def reply_keyboard_suggestions(recent: list[str]) -> dict[str, Any]:
    buttons = [[{"text": item}] for item in recent[:5]]
    buttons.append([{"text": "لغو"}])
    return {"keyboard": buttons, "resize_keyboard": True, "one_time_keyboard": True}


def inline_confirm_asset(symbol: str) -> dict[str, Any]:
    return {"inline_keyboard": [[
        {"text": "✅ OK / افزودن ارز", "callback_data": "asset_confirm"},
        {"text": "لغو", "callback_data": "asset_cancel"},
    ]]}


def inline_asset_timeframes(selected: str | None = None) -> dict[str, Any]:
    rows = [[{"text": "✓ تایم‌فریم ثابت موتور NEXUS-1H", "callback_data": "asset_tf_pick:1h"}]]
    rows.append([{"text": "✅ افزودن ارز با تایم‌فریم یک‌ساعته", "callback_data": "asset_tf_confirm"}])
    rows.append([{"text": "لغو", "callback_data": "asset_cancel"}])
    return {"inline_keyboard": rows}

def _chat_id(update: dict[str, Any]) -> str:
    if update.get("message"):
        return str((update["message"].get("chat") or {}).get("id", ""))
    callback = update.get("callback_query") or {}
    return str(((callback.get("message") or {}).get("chat") or {}).get("id", ""))


def _ack(callback: dict[str, Any], text: str = "انجام شد") -> None:
    try:
        telegram("answerCallbackQuery", {"callback_query_id": callback["id"], "text": text[:190]})
    except Exception:
        pass


def process_message(message: dict[str, Any], state: dict[str, Any]) -> None:
    text = (message.get("text") or "").strip()
    pending = state.get("pending") or {}
    if text in ("/start", "/menu"):
        state["pending"] = None
        main_menu(state)
        return
    if text == "لغو":
        state["pending"] = None
        send_message("انتخاب لغو شد.", {"remove_keyboard": True})
        main_menu(state)
        return
    if pending.get("action") != "waiting_asset":
        return
    try:
        contracts = fetch_futures_contracts()
    except Exception as exc:
        send_message(f"⚠️ دریافت فهرست بازار Kraken Futures ناموفق بود: {type(exc).__name__}")
        return
    contract = resolve_contract(text, contracts)
    if not contract:
        # Offer the closest real contract for a typed base, without silently mapping a quote.
        base_query = re.sub(r"(USDT|USDC|USD)$", "", _normalized_pair(text))
        matches = [
            row for row in contracts
            if str(row.get("pair", "")).upper().split(":", 1)[0] == base_query
        ]
        hint = ""
        if len(matches) == 1:
            hint = f"\nقرارداد واقعی موجود در Kraken Futures: {contract_label(matches[0])}\nنماد واردشده با بازار موجود یکسان نیست؛ اگر همین قرارداد را می‌خواهید، نماد دقیق بالا را وارد کنید."
        send_message(
            f"❌ نماد «{text}» به‌عنوان قرارداد پرپچوال فعال Kraken Futures پیدا نشد. نام/جفت‌ارز را بررسی کنید و دوباره بفرستید.{hint}",
            reply_keyboard_suggestions(state.get("recent_symbols", [])),
        )
        return
    state["pending"] = {
        "action": "choose_asset_timeframe",
        "symbol": str(contract["symbol"]).upper(),
        "pair": contract.get("pair"),
        "timeframe_draft": None,
    }
    send_message(
        f"قرارداد پیدا شد:\n{contract_label(contract)}\n\nتایم‌فریم مخصوص همین ارز را انتخاب کنید و سپس افزودن را بزنید.",
        inline_asset_timeframes(),
    )


def process_callback(callback: dict[str, Any], state: dict[str, Any]) -> None:
    # Acknowledge every tap immediately so Telegram does not keep spinning.
    _ack(callback)
    action = str(callback.get("data") or "")
    pending = state.get("pending") or {}
    if action == "asset_start":
        state["pending"] = {"action": "waiting_asset"}
        recent = state.get("recent_symbols", [])[:5]
        send_message(
            "نام نماد یا جفت‌ارز را دقیقاً از بازار Kraken Futures وارد کنید.\nنمونه: PF_XAUTUSD یا XAUT/USD\nپس از پیدا شدن قرارداد، OK را بزنید.",
            reply_keyboard_suggestions(recent),
        )
    elif action.startswith("asset_tf_pick:") and pending.get("action") == "choose_asset_timeframe":
        tf = action.split(":", 1)[1]
        if tf in TIMEFRAMES:
            pending["timeframe_draft"] = tf
            state["pending"] = pending
            send_message(
                f"تایم‌فریم انتخاب‌شده برای {pending.get('symbol')}: { {'1h':'۱ ساعته','4h':'۴ ساعته','1d':'۱ روزه'}[tf] }\nبرای ثبت ارز و تایم‌فریم با هم، افزودن را بزنید.",
                inline_asset_timeframes(tf),
            )
    elif action == "asset_tf_confirm" and pending.get("action") == "choose_asset_timeframe":
        symbol = str(pending.get("symbol", "")).upper()
        tf = pending.get("timeframe_draft")
        if not symbol or tf not in TIMEFRAMES:
            send_message("ابتدا تایم‌فریم همین ارز را انتخاب کنید.", inline_asset_timeframes())
            return
        chosen = state.setdefault("selected_symbols", [])
        if symbol not in chosen:
            chosen.append(symbol)
        state.setdefault("selected_timeframes", {})[symbol] = tf
        state.setdefault("asset_enabled", {}).setdefault(symbol, True)
        recent = state.setdefault("recent_symbols", [])
        state["recent_symbols"] = ([symbol] + [item for item in recent if item != symbol])[:5]
        state["pending"] = None
        send_message(
            f"✅ {symbol} با تایم‌فریم { {'1h':'۱ ساعته','4h':'۴ ساعته','1d':'۱ روزه'}[tf] } به فهرست پایش اضافه شد.",
            {"remove_keyboard": True},
        )
        main_menu(state)
    elif action == "asset_cancel":
        state["pending"] = None
        send_message("افزودن ارز لغو شد.", {"remove_keyboard": True})
        main_menu(state)
    elif action.startswith("toggle_asset:"):
        symbol = action.split(":", 1)[1].upper()
        if symbol not in state.get("selected_symbols", []):
            _ack(callback, "این ارز دیگر در فهرست پایش نیست")
            return
        enabled = state.setdefault("asset_enabled", {})
        enabled[symbol] = not enabled.get(symbol, True)
        status = "فعال شد" if enabled[symbol] else "متوقف شد"
        edit_main_menu_keyboard(callback, state)
    elif action == "remove_start":
        state["pending"] = {"action": "remove_asset"}
        if not state.get("selected_symbols"):
            send_message("در حال حاضر ارزی در فهرست پایش وجود ندارد.", {"inline_keyboard": [[{"text": "↩️ بازگشت", "callback_data": "remove_cancel"}]]})
        else:
            send_message("برای حذف از پایش، دکمه ارز موردنظر را بزنید:", inline_remove_symbols(state))
    elif action.startswith("remove_symbol:") and pending.get("action") == "remove_asset":
        symbol = action.split(":", 1)[1].upper()
        if remove_selected_symbol(state, symbol):
            send_message(f"✅ {symbol} از فهرست پایش حذف شد و دیگر گزارش تغییر وضعیت برای آن ارسال نمی‌شود.")
        else:
            send_message("این ارز در فهرست پایش نیست یا قبلاً حذف شده است.")
        state["pending"] = {"action": "remove_asset"} if state.get("selected_symbols") else None
        if state.get("selected_symbols"):
            send_message("برای حذف ارز دیگری، یکی از دکمه‌ها را بزنید:", inline_remove_symbols(state))
        else:
            send_message("فهرست پایش خالی شد.", {"inline_keyboard": [[{"text": "↩️ بازگشت به منو", "callback_data": "remove_cancel"}]]})
    elif action == "remove_cancel":
        state["pending"] = None
        main_menu(state)
    elif action == "report_current":
        state["pending"] = None
        report_current_status(state)
    else:
        _ack(callback, "این گزینه دیگر فعال نیست")
        return


def process_updates(state: dict[str, Any], max_seconds: int = LISTENER_WINDOW_SECONDS) -> None:
    token = env_required("TELEGRAM_BOT_TOKEN")
    chat_id = env_required("TELEGRAM_CHAT_ID")
    offset = int(state.get("telegram_offset", 0))
    deadline = time.monotonic() + max_seconds
    while time.monotonic() < deadline:
        try:
            response = requests.get(
                f"{TELEGRAM_API}/bot{token}/getUpdates",
                params={"offset": offset, "timeout": LONG_POLL_SECONDS, "allowed_updates": json.dumps(["message", "callback_query"])},
                timeout=LONG_POLL_SECONDS + 10,
            )
            if response.status_code == 429:
                retry_after = int(response.json().get("parameters", {}).get("retry_after", 5))
                time.sleep(min(30, max(1, retry_after)))
                continue
            response.raise_for_status()
            body = response.json()
            if not body.get("ok"):
                raise RuntimeError(f"Telegram getUpdates failed: {body.get('description')}")
        except (requests.RequestException, RuntimeError) as exc:
            print(f"Telegram listener poll error: {type(exc).__name__}: {exc}; retrying.", flush=True)
            time.sleep(5)
            continue
        for update in sorted(body.get("result", []), key=lambda item: item["update_id"]):
            if _chat_id(update) != chat_id:
                offset = int(update["update_id"]) + 1
                state["telegram_offset"] = offset
                write_state(state)
                continue
            if update.get("message"):
                process_message(update["message"], state)
            elif update.get("callback_query"):
                process_callback(update["callback_query"], state)
            offset = int(update["update_id"]) + 1
            state["telegram_offset"] = offset
            write_state(state)
        if not body.get("result"):
            continue


def closed_candles(raw: list[dict[str, Any]], interval_seconds: int) -> list[dict[str, Any]]:
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    rows = []
    for candle in raw:
        try:
            stamp = float(candle.get("time"))
            if stamp < 10_000_000_000:
                stamp *= 1000
            values = {key: float(candle[key]) for key in ("open", "high", "low", "close")}
        except (KeyError, TypeError, ValueError):
            continue
        if stamp + interval_seconds * 1000 > now_ms:
            continue
        rows.append({"time": int(stamp), **values, "volume": float(candle.get("volume") or 0)})
    unique = {row["time"]: row for row in rows}
    return [unique[key] for key in sorted(unique)]


def tehran_now() -> str:
    return datetime.now(timezone.utc).astimezone(TEHRAN).strftime("%Y-%m-%d %H:%M:%S")


def _start_trigger_label(result: dict[str, Any], timeframe: str) -> str:
    item = (result.get("timeframes") or {}).get(timeframe) or {}
    trigger = item.get("swing_trigger") or {}
    if trigger.get("ready"):
        return "آماده"
    status = item.get("status")
    if status == "not_requested":
        return "غیرفعال؛ مجوز BTC ندارد"
    if status == "not_confirmed":
        return "غیرفعال؛ تأیید ۴H ندارد"
    if status == "insufficient_history":
        return "داده ناکافی"
    if status == "fetch_error":
        return "خطای دریافت"
    if status == "ok":
        return "هنوز آماده نیست"
    return "نامشخص"


def format_report(symbol: str, timeframe: str, result: dict[str, Any], extended_report: str = "") -> str:
    btc_gate = result.get("btc_direction_gate") or "نامشخص"
    return (
        f"‏DIRECTION | موتور فعال: NEXUS-1H\n"
        f"ارز: {symbol}\n"
        f"تایم‌فریم تشخیص: 1H\n"
        f"جهت: {result.get('direction_fa', 'نامشخص')}\n"
        f"مرحله: {result.get('stage_fa', 'نامشخص')}\n"
        f"قدرت روند: {result.get('trend_strength_fa', 'نامشخص')}\n"
        f"امتیاز جهت: {result.get('trend_score') if result.get('trend_score') is not None else '—'}\n"
        f"ADX(14): {result.get('adx14') if result.get('adx14') is not None else '—'}\n"
        f"RSI(14): {result.get('rsi14') if result.get('rsi14') is not None else '—'}\n"
        f"تأیید جهت ۴H: {'بله' if result.get('four_hour_confirmed') else 'خیر'} ({result.get('scan_direction_4h', 'نامشخص')})\n"
        f"مجاز طبق جهت BTC: {'بله' if result.get('market_direction_allowed') else 'خیر'} ({btc_gate})\n"
        f"شروع ۱۵m: {_start_trigger_label(result, '15m')} | "
        f"شروع ۳۰m: {_start_trigger_label(result, '30m')}\n"
        f"زمان تهران: {tehran_now()}"
        + (f"\n\nگزارش کمکی اندیکاتورها (مرجع جهت، موتور NEXUS-1H بالاست):\n{extended_report}" if extended_report else "")
    )

def _direction_ticker_price(client: KrakenPublicClient, symbol: str) -> float | None:
    cached = getattr(client, "_direction_ticker_map", None)
    if cached is None:
        try:
            cached = {
                str(row.get("symbol", "")).upper(): row
                for row in client.get_perpetual_tickers()
                if row.get("symbol")
            }
            setattr(client, "_direction_ticker_map", cached)
        except Exception:
            cached = {}
            setattr(client, "_direction_ticker_map", cached)
    try:
        value = float((cached.get(symbol) or {}).get("last"))
        return value if value > 0 else None
    except (TypeError, ValueError):
        return None


def analyze_symbol(client: KrakenPublicClient, symbol: str, timeframe: str) -> dict[str, Any]:
    if timeframe != "1h":
        raise ValueError("DIRECTION runs only the copied NEXUS-1H engine.")

    candles_1h = closed_candles(client.get_candles(symbol, "1h", 240), 3600)
    candles_4h = closed_candles(client.get_candles(symbol, "4h", 24 * 60), 4 * 3600)
    if len(candles_1h) < 55:
        raise RuntimeError(
            f"داده بسته‌شده 1H کافی نیست: {len(candles_1h)} کندل از حداقل ۵۵ مورد لازم."
        )

    # NEXUS-1H uses the BTC 1H regime as the market-direction gate.
    if symbol == "PF_XBTUSD":
        btc_regime = analyze_btc_market_regime(candles_1h, candles_4h)
        setattr(client, "_direction_btc_regime", btc_regime)
    else:
        btc_regime = getattr(client, "_direction_btc_regime", None)
        if btc_regime is None:
            btc_1h = closed_candles(client.get_candles("PF_XBTUSD", "1h", 240), 3600)
            btc_4h = closed_candles(client.get_candles("PF_XBTUSD", "4h", 24 * 60), 4 * 3600)
            if len(btc_1h) < 80 or len(btc_4h) < 55:
                raise RuntimeError("داده بسته‌شده BTC برای فیلتر جهت بازار کافی نیست.")
            btc_regime = analyze_btc_market_regime(btc_1h, btc_4h)
            setattr(client, "_direction_btc_regime", btc_regime)
    btc_direction = ((btc_regime.get("timeframes") or {}).get("1h") or {}).get("direction")

    h1_preview = classify_asset_timeframe(candles_1h)
    h4_preview = classify_asset_timeframe(candles_4h)
    h1_direction, h4_direction = h1_preview.get("direction"), h4_preview.get("direction")
    candidate_direction = (
        h1_direction if h1_direction in ("bullish", "bearish") and h4_direction == h1_direction
        else "unknown"
    )
    if candidate_direction in ("bullish", "bearish") and candidate_direction == btc_direction:
        candles_15m = closed_candles(client.get_candles(symbol, "15m", 72), 15 * 60)
        if len(candles_15m) < 50:
            candles_15m = []
    else:
        candles_15m = []

    result = analyze_asset(
        candles_1h, candles_4h, candles_15m, btc_direction,
        _direction_ticker_price(client, symbol),
    )
    if symbol == "PF_XBTUSD":
        btc_1h_regime = (btc_regime.get("timeframes") or {}).get("1h") or {}
        if btc_1h_regime.get("status") == "ok":
            result["direction"] = btc_1h_regime.get("direction", result.get("direction"))
            result["direction_fa"] = btc_1h_regime.get("direction_fa", result.get("direction_fa"))
            result["stage"] = btc_1h_regime.get("stage", result.get("stage"))
            result["stage_fa"] = btc_1h_regime.get("stage_fa", result.get("stage_fa"))
    result["last_closed_candle_time"] = candles_1h[-1]["time"]
    result["btc_regime"] = btc_regime
    return result

def report_current_status(state: dict[str, Any]) -> None:
    """Serve the most recent persisted scan snapshot; never query Kraken or start a scan."""
    configured_symbols = list(dict.fromkeys(str(s).upper() for s in state.get("selected_symbols", []) if s))
    enabled = state.get("asset_enabled") or {}
    symbols = [symbol for symbol in configured_symbols if enabled.get(symbol, True)]
    timeframes = {symbol: "1h" for symbol in configured_symbols}
    state["selected_timeframes"] = timeframes
    if not configured_symbols:
        send_message("هنوز ارزی برای پایش انتخاب نشده است. ابتدا از دکمه «انتخاب ارز» استفاده کنید.")
        main_menu(state)
        return
    if not symbols:
        send_message("تمام ارزها فعلاً متوقف هستند؛ برای دریافت گزارش، دکمه قرمز ارز موردنظر را سبز کنید.")
        main_menu(state)
        return
    missing_timeframes = [symbol for symbol in symbols if timeframes.get(symbol) not in TIMEFRAMES]
    if missing_timeframes:
        send_message("برای این ارزها تایم‌فریم ثبت نشده است؛ آن‌ها را حذف و دوباره با تایم‌فریم انتخاب کنید: " + ", ".join(missing_timeframes))
        main_menu(state)
        return
    try:
        snapshot = read_latest_snapshot()
    except Exception as exc:
        send_message(f"⚠️ دریافت آخرین گزارش ذخیره‌شده ممکن نشد؛ هیچ اسکن لحظه‌ای اجرا نشد.\n{type(exc).__name__}: {str(exc)[:240]}")
        main_menu(state)
        return
    if not snapshot:
        send_message("هنوز هیچ چرخه اسکن کاملی گزارش ذخیره‌شده تولید نکرده است. پس از اولین چرخه موفق، این دکمه گزارش ذخیره‌شده را فوری ارسال می‌کند.")
        main_menu(state)
        return
    snapshot_tf = snapshot.get("timeframe")
    generated_at = snapshot.get("generated_at")
    age_seconds = _snapshot_age_seconds(generated_at)
    age_text = "نامشخص" if age_seconds is None else f"{max(0, int(age_seconds))} ثانیه"
    header = (
        "📊 DIRECTION | آخرین وضعیت ذخیره‌شده چرخه اسکن\n"
        f"زمان ثبت چرخه: {tehran_from_iso(generated_at)}\n"
        f"سن snapshot: {age_text}\n"
        f"تعداد ارزهای انتخاب‌شده فعلی: {len(symbols)}\n"
        "منبع گزارش: آخرین خروجی ذخیره‌شده؛ بدون اسکن جدید و بدون درخواست داده از Kraken."
    )
    if age_seconds is None or age_seconds > 15 * 60 or age_seconds < -5 * 60:
        header += "\n⚠️ هشدار: snapshot قدیمی یا زمان آن نامعتبر است؛ فقط آخرین داده ذخیره‌شده نمایش داده می‌شود."
    reports = snapshot.get("assets") if isinstance(snapshot.get("assets"), dict) else {}
    send_report_chunks(header)
    sent = 0
    for symbol in symbols:
        item = reports.get(symbol) if isinstance(reports, dict) else None
        expected_tf = timeframes.get(symbol)
        if isinstance(item, dict) and item.get("timeframe") and item.get("timeframe") != expected_tf:
            send_message(f"⚠️ {symbol}: تایم‌فریم گزارش ذخیره‌شده ({str(item.get('timeframe')).upper()}) با انتخاب فعلی ({expected_tf.upper()}) یکسان نیست.")
            continue
        if not isinstance(item, dict):
            send_message(f"⚠️ {symbol}: در آخرین چرخه snapshot گزارشی ثبت نشده است.")
            continue
        report_text = str(item.get("report_text") or "")
        if item.get("status") != "ok" and item.get("error"):
            send_message(f"⚠️ {symbol}: چرخه اخیر با خطا روبه‌رو شد؛ آخرین گزارش موفق این ارز مربوط به {tehran_from_iso(item.get('last_success_at'))} است.\n{str(item.get('error'))[:220]}")
        if report_text:
            send_report_chunks(report_text.replace(
                "DIRECTION | تغییر وضعیت روند",
                "DIRECTION | آخرین وضعیت ذخیره‌شده",
                1,
            ))
            sent += 1
        else:
            send_message(f"⚠️ {symbol}: هنوز گزارش موفقی برای این ارز ذخیره نشده است.")
    send_message(f"پایان گزارش ذخیره‌شده: {sent} از {len(symbols)} ارز دارای گزارش متنی هستند.")
    main_menu(state)


def _snapshot_age_seconds(value: Any) -> float | None:
    if not value:
        return None
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - stamp.astimezone(timezone.utc)).total_seconds()
    except (TypeError, ValueError):
        return None


def tehran_from_iso(value: Any) -> str:
    if not value:
        return "نامشخص"
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return stamp.astimezone(TEHRAN).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return "نامشخص"


BTC_DIRECTION_WINDOW_SECONDS = 3 * 60 * 60


def _load_btc_regime(client: KrakenPublicClient) -> dict[str, Any]:
    """Use the same closed-candle BTC 1H/4H inputs and classifier as Nexus-1H."""
    candles_1h = closed_candles(client.get_candles("PF_XBTUSD", "1h", 240), 3600)
    candles_4h = closed_candles(client.get_candles("PF_XBTUSD", "4h", 24 * 60), 4 * 3600)
    if len(candles_1h) < 80 or len(candles_4h) < 55:
        raise RuntimeError("داده بسته‌شده BTC برای تشخیص همسان با NEXUS-1H کافی نیست.")
    return analyze_btc_market_regime(candles_1h, candles_4h)


def _publish_nexus_btc_lifecycle_transition(
    btc_regime: dict[str, Any], state: dict[str, Any]
) -> bool:
    """Mirror Nexus-1H BTC direction/stage transition notifications and state keys."""
    profile = ((btc_regime.get("timeframes") or {}).get("1h") or {})
    if profile.get("status") != "ok":
        return False
    direction = str(profile.get("direction") or "").strip().lower()
    stage_raw = str(profile.get("stage") or "").strip().lower()
    direction_map = {
        "bullish": "صعودی", "bearish": "نزولی",
        "neutral": "خنثی", "range": "خنثی", "sideways": "خنثی",
    }
    if direction not in direction_map:
        return False
    stage_map = {
        "early": "شروع / انتقال", "developing": "شروع / انتقال",
        "transition": "شروع / انتقال",
        "middle": "ادامه", "persistent": "ادامه",
        "late": "خستگی", "late_or_extended": "خستگی",
    }
    stage_fa = stage_map.get(stage_raw) if direction in ("bullish", "bearish") else None
    direction_key = "btc_lifecycle_1h_direction"
    stage_key = "btc_lifecycle_1h_stage_key"
    previous_direction = state.get(direction_key)
    previous_stage_key = state.get(stage_key)
    current_stage_key = f"{direction}:{stage_raw}" if stage_fa else None
    direction_changed = previous_direction is not None and previous_direction != direction
    stage_changed = (
        previous_direction == direction
        and current_stage_key is not None
        and previous_stage_key is not None
        and previous_stage_key != current_stage_key
    )
    if previous_direction is None:
        state[direction_key] = direction
        if current_stage_key:
            state[stage_key] = current_stage_key
        return False
    if direction_changed or stage_changed:
        dot = "🟢" if direction == "bullish" else "🔴" if direction == "bearish" else "🟡"
        lines = [
            f"{dot} ₿ NEXUS FUTURES | گزارش مستقل تغییر روند بیت‌کوین (1H)",
            f"جهت فعلی BTC: {direction_map[direction]}",
        ]
        if direction_changed:
            lines.append(
                f"تغییر جهت: {direction_map.get(previous_direction, 'نامشخص')} ← {direction_map[direction]}"
            )
            if stage_fa:
                lines.append(f"مرحله آغازین جهت جدید: {stage_fa}")
        elif stage_changed:
            previous_stage = str(previous_stage_key).split(":", 1)[-1]
            lines.append(
                f"تغییر مرحله روند {direction_map[direction]}: "
                f"{stage_map.get(previous_stage, 'نامشخص')} ← {stage_fa}"
            )
        previous_stage = (
            str(previous_stage_key).split(":", 1)[-1].strip().lower()
            if previous_stage_key else None
        )
        early_stages = {"early", "developing", "transition"}
        entered_early_stage = (
            direction in ("bullish", "bearish")
            and stage_raw in early_stages
            and previous_stage not in early_stages
        )
        direction_flip = (
            direction_changed
            and previous_direction in ("bullish", "bearish")
            and direction in ("bullish", "bearish")
        )
        open_signal_window = direction_flip or entered_early_stage
        if open_signal_window:
            window_start = datetime.now(timezone.utc)
            window_end = window_start.timestamp() + BTC_DIRECTION_WINDOW_SECONDS
            state["btc_direction_signal_window"] = {
                "direction": direction,
                "stage": stage_raw,
                "started_at": window_start.isoformat(),
                "expires_at": datetime.fromtimestamp(window_end, timezone.utc).isoformat(),
                "trigger": (
                    "reported_btc_1h_direction_flip"
                    if direction_flip else "reported_btc_1h_new_trend_start"
                ),
                "previous_direction": previous_direction,
                "previous_stage": previous_stage,
            }
            lines.append(
                "مهلت صدور سیگنال فقط سه ساعت از زمان شروع روند جدید BTC باز است؛ "
                "فهرست تا زمان وجود روند مشخص صعودی/نزولی به‌روزرسانی می‌شود."
            )
        elif direction_changed and direction not in ("bullish", "bearish"):
            state["btc_direction_signal_window"] = {
                "direction": direction,
                "started_at": None,
                "expires_at": None,
                "trigger": "btc_direction_became_neutral",
            }
            lines.append("با خنثی شدن جهت BTC، تشکیل فهرست و صدور سیگنال متوقف می‌شود.")
        elif stage_changed:
            lines.append("تغییر مرحله به میانه/انتهای روند، پنجره سه‌ساعته را تمدید یا دوباره فعال نمی‌کند.")
        lines.append(
            "فهرست با وجود روند مشخص BTC به‌روزرسانی می‌شود؛ صدور سیگنال علاوه بر هم‌جهتی، "
            "به پنجره سه‌ساعته شروع روند وابسته است."
        )
        try:
            send_message("\n".join(lines))
        except Exception as exc:
            print(
                f"NEXUS BTC lifecycle notification failed: {type(exc).__name__}: {exc}",
                flush=True,
            )
            return False
    state[direction_key] = direction
    if current_stage_key:
        state[stage_key] = current_stage_key
    elif direction == "neutral":
        state[stage_key] = None
    return True


def scan_selected_assets(state: dict[str, Any], scan_state: dict[str, Any] | None = None) -> None:
    configured_symbols = list(dict.fromkeys(str(s).upper() for s in state.get("selected_symbols", []) if s))
    enabled = state.get("asset_enabled") or {}
    symbols = [symbol for symbol in configured_symbols if enabled.get(symbol, True)]
    timeframes = {symbol: "1h" for symbol in symbols}
    state["selected_timeframes"] = {symbol: "1h" for symbol in configured_symbols}
    invalid = [symbol for symbol in symbols if timeframes.get(symbol) not in TIMEFRAMES]
    scan_state = scan_state if scan_state is not None else read_scan_state()
    last_state = scan_state.setdefault("last_state", {})
    client = KrakenPublicClient(timeout=25, workers=3)
    try:
        btc_regime = _load_btc_regime(client)
        setattr(client, "_direction_btc_regime", btc_regime)
        _publish_nexus_btc_lifecycle_transition(btc_regime, scan_state)
    except Exception as exc:
        print(f"DIRECTION BTC lifecycle check failed: {type(exc).__name__}: {exc}", flush=True)
    if not configured_symbols or not symbols or invalid:
        print(f"DIRECTION asset scan skipped; BTC lifecycle monitor remains active: {invalid}.", flush=True)
        write_scan_state(scan_state)
        return
    previous_snapshot = read_latest_snapshot() or {}
    previous_assets = previous_snapshot.get("assets") if isinstance(previous_snapshot.get("assets"), dict) else {}
    snapshot = {
        "schema_version": "direction.latest_snapshot.v1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "timeframes": {symbol: timeframes[symbol] for symbol in symbols},
        "selected_symbols": symbols,
        "assets": {},
    }
    # Keep comparison baselines for paused assets; clear only assets actually removed.
    for stale_symbol in set(last_state) - set(configured_symbols):
        last_state.pop(stale_symbol, None)
    for symbol in symbols:
        timeframe = timeframes[symbol]
        try:
            result = analyze_symbol(client, symbol, timeframe)
            if result.get("status") != "ok":
                raise RuntimeError("تحلیل روند در این چرخه نتیجه معتبر نداد.")
            extended_report = build_extended_report(client, symbol)
            report_text = format_report(symbol, timeframe, result, extended_report)
            snapshot["assets"][symbol] = {
                "timeframe": timeframe,
                "status": "ok",
                "last_success_at": snapshot["generated_at"],
                "direction": result.get("direction"),
                "stage": result.get("stage"),
                "four_hour_confirmed": result.get("four_hour_confirmed"),
                "scan_direction_4h": result.get("scan_direction_4h"),
                "market_direction_allowed": result.get("market_direction_allowed"),
                "start_15m_ready": result.get("start_15m_ready"),
                "start_30m_ready": result.get("start_30m_ready"),
                "engine": "NEXUS-1H",
                "last_closed_candle_time": result.get("last_closed_candle_time"),
                "report_text": report_text,
            }
            signature = {"direction": result.get("direction"), "stage": result.get("stage")}
            for key in ("four_hour_confirmed", "market_direction_allowed", "start_15m_ready", "start_30m_ready"):
                if key in result:
                    signature[key] = result.get(key)
            # Asset snapshots remain available to the existing technical/report UI.
            # Automatic direction/stage alerts are emitted only by the Nexus-identical BTC lifecycle.
            last_state.setdefault(symbol, {})[timeframe] = signature
        except Exception as exc:
            previous = previous_assets.get(symbol) if isinstance(previous_assets, dict) else None
            snapshot["assets"][symbol] = {
                "timeframe": timeframe,
                "status": "error",
                "error": f"{type(exc).__name__}: {str(exc)[:240]}",
                "last_success_at": previous.get("last_success_at") if isinstance(previous, dict) else None,
                "direction": previous.get("direction") if isinstance(previous, dict) else None,
                "stage": previous.get("stage") if isinstance(previous, dict) else None,
                "engine": "NEXUS-1H",
                "last_closed_candle_time": previous.get("last_closed_candle_time") if isinstance(previous, dict) else None,
                "report_text": previous.get("report_text") if isinstance(previous, dict) else "",
            }
            print(f"DIRECTION snapshot error for {symbol}: {snapshot['assets'][symbol]['error']}", flush=True)
    # Publish one atomic, cycle-level manifest after every selected symbol has been evaluated.
    write_latest_snapshot(snapshot)
    write_scan_state(scan_state)




def dispatch_listener_restart() -> None:
    repository = env_required("GITHUB_REPOSITORY")
    url = f"{GITHUB_API}/repos/{repository}/actions/workflows/{LISTENER_WORKFLOW}/dispatches"
    headers = {**github_headers(), "Accept": "application/vnd.github+json"}
    for attempt in range(5):
        try:
            response = requests.post(url, headers=headers, json={"ref": "main"}, timeout=30)
            if response.status_code in (201, 204):
                print("DIRECTION Telegram listener: successor dispatched.", flush=True)
                return
            if response.status_code == 429 or response.status_code >= 500:
                raise RuntimeError(f"GitHub dispatch HTTP {response.status_code}: {response.text[:200]}")
            response.raise_for_status()
        except (requests.RequestException, RuntimeError) as exc:
            if attempt == 4:
                raise RuntimeError(f"Could not restart DIRECTION Telegram listener: {exc}") from exc
            time.sleep(min(30, 2 ** (attempt + 1)))


def listener_main() -> None:
    env_required("TELEGRAM_BOT_TOKEN")
    env_required("TELEGRAM_CHAT_ID")
    env_required("GITHUB_TOKEN")
    env_required("GITHUB_REPOSITORY")
    telegram("deleteWebhook", {"drop_pending_updates": "false"})
    state, _ = read_state()
    print("DIRECTION Telegram long-poll listener started.", flush=True)
    try:
        process_updates(state, max_seconds=LISTENER_WINDOW_SECONDS)
    finally:
        dispatch_listener_restart()


def main() -> None:
    env_required("TELEGRAM_BOT_TOKEN")
    env_required("TELEGRAM_CHAT_ID")
    env_required("GITHUB_TOKEN")
    env_required("GITHUB_REPOSITORY")
    state, _ = read_state()
    scan_selected_assets(state, read_scan_state())


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "listener":
        listener_main()
    else:
        main()
