"""Notification adapters. Telegram first; ntfy included as a second adapter proving the interface.
Future: email, Pushover, WhatsApp Business provider -> implement ``Notifier`` and register in ``build_notifiers``.
"""

from __future__ import annotations

import html
import logging
from abc import ABC, abstractmethod
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.orm import Session

from common.config import Settings
from common.timeutil import fmt_ist

log = logging.getLogger("sip.notify")

DISCLAIMER = "This is a research alert, not investment advice."
TITLES = {
    "APPROACHING_SUPPORT": "is approaching a support zone",
    "ENTERING_SUPPORT": "entered a support zone",
    "REVERSAL_CONFIRMATION": "shows a reversal confirmation at support",
    "SUPPORT_BROKEN": "broke below a support zone",
    "SUPPORT_RECLAIMED": "reclaimed a broken support zone",
    "APPROACHING_RESISTANCE": "is approaching a resistance zone",
    "RESISTANCE_BREAKOUT": "broke out above resistance",
}


class NotifyError(Exception):
    pass


class Notifier(ABC):
    name = "base"

    @abstractmethod
    def send(self, message: str) -> None: ...


class TelegramNotifier(Notifier):
    name = "telegram"

    def __init__(self, token: str, chat_id: str, transport: httpx.BaseTransport | None = None) -> None:
        self._token, self._chat = token, chat_id
        self._client = httpx.Client(timeout=15.0, transport=transport)

    def send(self, message: str) -> None:
        try:
            r = self._client.post(
                f"https://api.telegram.org/bot{self._token}/sendMessage",
                json={"chat_id": self._chat, "text": message, "parse_mode": "HTML",
                      "disable_web_page_preview": True},
            )
        except httpx.HTTPError as exc:  # never include the URL (it contains the token)
            raise NotifyError(f"telegram network error: {type(exc).__name__}") from None
        if r.status_code != 200:
            raise NotifyError(f"telegram HTTP {r.status_code}")


class NtfyNotifier(Notifier):
    name = "ntfy"

    def __init__(self, url: str, transport: httpx.BaseTransport | None = None) -> None:
        self._url = url
        self._client = httpx.Client(timeout=15.0, transport=transport)

    def send(self, message: str) -> None:
        plain = html.unescape(message.replace("<b>", "").replace("</b>", ""))
        try:
            r = self._client.post(self._url, content=plain.encode("utf-8"), headers={"Title": "Stock Intelligence Pi"})
        except httpx.HTTPError as exc:
            raise NotifyError(f"ntfy network error: {type(exc).__name__}") from None
        if r.status_code >= 300:
            raise NotifyError(f"ntfy HTTP {r.status_code}")


def build_notifiers(settings: Settings) -> list[Notifier]:
    out: list[Notifier] = []
    tok = settings.telegram_bot_token.get_secret_value()
    if tok and settings.telegram_chat_id:
        out.append(TelegramNotifier(tok, settings.telegram_chat_id))
    if settings.ntfy_url:
        out.append(NtfyNotifier(settings.ntfy_url))
    return out


def _px(v: Any) -> str:
    return "-" if v is None else f"₹{float(v):,.2f}"


def format_alert(ev: dict[str, Any], symbol: str, dashboard_url: str) -> str:
    snap = ev.get("indicator_snapshot") or {}
    e = html.escape
    lines = []
    if ev.get("is_demo"):
        lines.append("⚠️ <b>DEMO DATA - synthetic prices, not a live market alert</b>")
    lines.append(f"<b>{e(symbol)}</b> {TITLES.get(ev['trigger_type'], ev['trigger_type'])}")
    lines.append("")
    lines.append(f"Current price: {_px(ev['trigger_price'])}")
    if ev.get("zone_low") is not None:
        kind = "Resistance" if "RESISTANCE" in ev["trigger_type"] else "Support"
        lines.append(f"{kind} zone: {_px(ev['zone_low'])}–{_px(ev['zone_high'])}")
        lines.append(f"Distance: {float(ev.get('distance_pct') or 0):.1f}%")
    if ev.get("strength") is not None:
        lines.append(f"{'Zone' if 'RESISTANCE' in ev['trigger_type'] else 'Support'} strength: {float(ev['strength']):.0f}/100")
    if ev.get("test_count") is not None:
        lines.append(f"Previous tests: {ev['test_count']}")
    if snap.get("rsi_14") is not None:
        lines.append(f"RSI: {snap['rsi_14']:.0f}")
    if snap.get("rel_volume") is not None:
        lines.append(f"Relative volume: {snap['rel_volume']:.1f}x")
    if snap.get("sma_50") is not None:
        lines.append(f"50 DMA: {_px(snap['sma_50'])}")
    if snap.get("sma_200") is not None:
        lines.append(f"200 DMA: {_px(snap['sma_200'])}")
    if ev.get("invalidation_level") is not None:
        lines.append(f"Invalidation level: {_px(ev['invalidation_level'])}")
    reasons = ev.get("reasons") or []
    if reasons:
        lines += ["", "Reasons:"] + [f"- {e(str(r))}" for r in reasons]
    lines += ["", f"Data timestamp: {fmt_ist(ev['triggered_at'])}",
              f"Open dashboard: {e(dashboard_url.rstrip('/'))}/?symbol={e(symbol)}", "", f"<i>{DISCLAIMER}</i>"]
    return "\n".join(lines)


def dispatch_pending(s: Session, notifiers: list[Notifier], dashboard_url: str, limit: int = 25) -> dict[str, int]:
    """Send PENDING/FAILED alerts (oldest first, max ``limit`` per run to avoid floods)."""
    rows = s.execute(
        text(
            """SELECT a.id, a.trigger_type, a.triggered_at, a.trigger_price, a.zone_low, a.zone_high, a.strength,
                      a.invalidation_level, a.distance_pct, a.reasons, a.indicator_snapshot, a.is_demo, i.symbol,
                      (SELECT test_count FROM sr_zones z WHERE z.instrument_id=a.instrument_id
                         AND z.zone_low <= a.zone_low AND z.zone_high >= a.zone_low ORDER BY calc_date DESC LIMIT 1) AS test_count
               FROM alert_events a JOIN instruments i ON i.id = a.instrument_id
               WHERE a.notification_status IN ('PENDING','FAILED') AND a.created_at > now() - interval '2 days'
               ORDER BY a.triggered_at LIMIT :n FOR UPDATE OF a SKIP LOCKED"""
        ),
        {"n": limit},
    ).mappings().all()
    sent = failed = 0
    for r in rows:
        if not notifiers:
            s.execute(text("UPDATE alert_events SET notification_status='NOT_CONFIGURED' WHERE id=:i"), {"i": r["id"]})
            continue
        msg = format_alert(dict(r), r["symbol"], dashboard_url)
        errs = []
        ok = False
        for n in notifiers:
            try:
                n.send(msg)
                ok = True
            except NotifyError as exc:
                errs.append(f"{n.name}: {exc}")
        if ok:
            sent += 1
            s.execute(text("UPDATE alert_events SET notification_status='SENT', notified_at=now(), notification_detail=:d WHERE id=:i"),
                      {"i": r["id"], "d": "; ".join(errs) or None})
        else:
            failed += 1
            s.execute(text("UPDATE alert_events SET notification_status='FAILED', notification_detail=:d WHERE id=:i"),
                      {"i": r["id"], "d": "; ".join(errs)[:500]})
    return {"sent": sent, "failed": failed}
