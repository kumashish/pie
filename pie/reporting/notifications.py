"""Webhook Alert Dispatcher for Telegram, Slack, Discord, and Custom Webhooks."""

import json
import os
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Optional

DEFAULT_MAX_TELEGRAM_MESSAGES = 3
DEFAULT_ALERT_QUEUE_PATH = Path("state/alerts/pending_alerts.json")


class NotificationDispatcher:
    """Dispatches real-time signal alerts to webhooks and messaging channels."""

    def __init__(
        self,
        telegram_token: Optional[str] = None,
        telegram_chat_id: Optional[str] = None,
        slack_url: Optional[str] = None,
        discord_url: Optional[str] = None,
        max_telegram_messages: Optional[int] = None,
    ):
        self.telegram_token = telegram_token or os.environ.get("TELEGRAM_BOT_TOKEN")
        # Load list of subscriber chat IDs from a separate JSON file (default path config/telegram_subscribers.json)
        self.telegram_subscribers = self._load_telegram_subscribers()
        # Fallback to single chat ID from env for backward compatibility
        self.telegram_chat_id = telegram_chat_id or os.environ.get("TELEGRAM_CHAT_ID")
        self.slack_url = slack_url or os.environ.get("SLACK_WEBHOOK_URL")
        self.discord_url = discord_url or os.environ.get("DISCORD_WEBHOOK_URL")
        self.max_telegram_messages = self._resolve_max_telegram_messages(max_telegram_messages)
        self._telegram_sent_count = 0

    @staticmethod
    def _resolve_max_telegram_messages(max_telegram_messages: Optional[int]) -> int:
        """Resolve per-run Telegram message cap (defaults to 3)."""
        if max_telegram_messages is not None:
            return max(0, int(max_telegram_messages))
        raw = os.environ.get("PIE_MAX_TELEGRAM_MESSAGES")
        if raw is not None:
            try:
                return max(0, int(raw))
            except ValueError:
                pass
        return DEFAULT_MAX_TELEGRAM_MESSAGES

    @staticmethod
    def _normalize_score(market_row: dict[str, Any]) -> float:
        """Return fit/conviction score normalized to a 0-10 scale."""
        score = market_row.get("fit_score", market_row.get("score", 0.0))
        if not isinstance(score, (int, float)):
            try:
                score = float(score)
            except (TypeError, ValueError):
                return 0.0
        if score > 10.0:
            return round(float(score) / 10.0, 1)
        return float(score)

    @classmethod
    def _is_high_conviction(cls, market_row: dict[str, Any]) -> bool:
        """Return True when the signal meets the market's alert score threshold."""
        score = cls._normalize_score(market_row)
        symbol = str(market_row.get("symbol", ""))
        is_indian = symbol.endswith(".NS") or symbol.startswith("^NSE") or symbol == "^BSESN"
        threshold = 7.0 if is_indian else 8.0
        return score >= threshold

    @classmethod
    def _is_exit_or_risk_alert(cls, market_row: dict[str, Any]) -> bool:
        """Return True for urgent exit, stop-loss, gamma, or risk circuit-breaker alerts."""
        if market_row.get("is_exit"):
            return True
        signal = str(market_row.get("signal", "")).lower()
        return any(k in signal for k in ("exit", "stop loss", "gamma", "review / roll", "circuit breaker"))

    @classmethod
    def _rank_alerts(cls, market_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Filter entries by conviction threshold while ALWAYS preserving exit/risk alerts."""
        best_by_key: dict[str, tuple[tuple[int, float], dict[str, Any]]] = {}
        for row in market_rows:
            is_urgent = cls._is_exit_or_risk_alert(row)
            if not is_urgent and not cls._is_high_conviction(row):
                continue
            key = str(row.get("symbol") or row.get("market") or id(row))
            priority = (1 if is_urgent else 0, cls._normalize_score(row))
            existing = best_by_key.get(key)
            if existing is None or priority > existing[0]:
                best_by_key[key] = (priority, row)
        ranked = sorted(best_by_key.values(), key=lambda item: item[0], reverse=True)
        return [row for _, row in ranked]

    def format_signal_message(self, market_row: dict[str, Any]) -> str:
        """Format a market signal row into a clean alert message."""
        market = market_row.get("market", market_row.get("symbol", "N/A"))
        strategy_name = market_row.get("strategy_name", market_row.get("trend", "N/A"))
        score = self._normalize_score(market_row)
        strategy_structure = market_row.get("strategy", "").replace("<br>", "\n  ")
        signal = market_row.get("signal", "Signal Update")
        ist_now = datetime.now(UTC) + timedelta(hours=5, minutes=30)
        now_str = ist_now.strftime("%Y-%m-%d %H:%M IST")

        return (
            f"🚨 *PORTFOLIO INTELLIGENCE ALERT*\n"
            f"• *Market*: {market}\n"
            f"• *Regime/Strategy*: {strategy_name}\n"
            f"• *Score*: {score}/10\n"
            f"• *Signal*: {signal}\n"
            f"• *Structure*:\n  {strategy_structure}\n"
            f"• *Timestamp*: {now_str}\n"
            f"• *Expiry*: {market_row.get('expiration').isoformat() if isinstance(market_row.get('expiration'), datetime) else market_row.get('expiration')}"
        )

    def send_telegram(self, message: str) -> bool:
        """Send notification via Telegram Bot API, enforcing max_telegram_messages."""
        if not self.telegram_token:
            return False
        if self._telegram_sent_count >= self.max_telegram_messages:
            return False
        # Use subscriber list if available, otherwise fallback to single chat ID
        targets = self.telegram_subscribers if self.telegram_subscribers else []
        if not targets and self.telegram_chat_id:
            targets = [self.telegram_chat_id]
        if not targets:
            return False
        successes = []
        for chat_id in targets:
            url = f"https://api.telegram.org/bot{self.telegram_token}/sendMessage"
            payload = {
                "chat_id": chat_id,
                "text": message,
                "parse_mode": "Markdown",
            }
            success = self._http_post(url, payload)
            successes.append(success)
        if any(successes):
            self._telegram_sent_count += 1
            return True
        return False

    def send_slack(self, message: str) -> bool:
        """Send notification via Slack Webhook."""
        if not self.slack_url:
            return False
        payload = {"text": message}
        return self._http_post(self.slack_url, payload)

    def send_discord(self, message: str) -> bool:
        """Send notification via Discord Webhook."""
        if not self.discord_url:
            return False
        payload = {"content": message}
        return self._http_post(self.discord_url, payload)

    def dispatch_all(self, market_row: dict[str, Any]) -> dict[str, bool]:
        """Dispatch signal message to all configured webhooks."""
        message = self.format_signal_message(market_row)
        results = {
            "telegram": self.send_telegram(message),
            "slack": self.send_slack(message),
            "discord": self.send_discord(message),
        }
        return results

    def dispatch_high_conviction_alert(self, market_row: dict[str, Any]) -> dict[str, bool]:
        """Dispatch real-time alert for high conviction setups (>=8.0/10, or >=7.0/10 for Indian markets)."""
        if self._is_high_conviction(market_row):
            return self.dispatch_all(market_row)
        return {"telegram": False, "slack": False, "discord": False}

    def dispatch_batch_alerts(
        self,
        market_rows: list[dict[str, Any]],
        max_messages: Optional[int] = None,
    ) -> list[dict[str, Any]]:
        """Rank alerts so exit/risk alerts always dispatch first, capping only entry alerts."""
        limit = self.max_telegram_messages if max_messages is None else max(0, int(max_messages))
        ranked = self._rank_alerts(market_rows)
        urgent = [row for row in ranked if self._is_exit_or_risk_alert(row)]
        entries = [row for row in ranked if not self._is_exit_or_risk_alert(row)]
        selected = urgent + entries[: max(0, limit - len(urgent))]
        dispatched: list[dict[str, Any]] = []
        for row in selected:
            if self._is_exit_or_risk_alert(row):
                # Bypass entry message cap for urgent exit/risk alerts.
                saved_limit = self.max_telegram_messages
                self.max_telegram_messages = max(saved_limit, self._telegram_sent_count + 1)
                try:
                    results = self.dispatch_all(row)
                finally:
                    self.max_telegram_messages = saved_limit
            else:
                results = self.dispatch_all(row)
            dispatched.append({"symbol": row.get("symbol"), "results": results})
        return dispatched

    def queue_high_conviction_alert(
        self,
        market_row: dict[str, Any],
        queue_path: Optional[Path] = None,
        is_exit: bool = False,
    ) -> bool:
        """Queue high-conviction entries and ALL exit/risk alerts for priority delivery."""
        urgent = is_exit or self._is_exit_or_risk_alert(market_row)
        if not urgent and not self._is_high_conviction(market_row):
            return False
        path = queue_path or Path(os.environ.get("PIE_ALERT_QUEUE_PATH", str(DEFAULT_ALERT_QUEUE_PATH)))
        path.parent.mkdir(parents=True, exist_ok=True)
        existing: list[dict[str, Any]] = []
        if path.exists():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, list):
                    existing = loaded
            except (json.JSONDecodeError, OSError):
                existing = []
        entry = dict(market_row)
        if isinstance(entry.get("expiration"), datetime):
            entry["expiration"] = entry["expiration"].isoformat()
        entry["is_exit"] = urgent
        existing.append(entry)
        path.write_text(json.dumps(existing, indent=2), encoding="utf-8")
        return True

    def flush_queued_alerts(
        self,
        queue_path: Optional[Path] = None,
        max_messages: Optional[int] = None,
    ) -> list[dict[str, Any]]:
        """Dispatch queued alerts and delete the queue only if no delivery failed."""
        path = queue_path or Path(os.environ.get("PIE_ALERT_QUEUE_PATH", str(DEFAULT_ALERT_QUEUE_PATH)))
        if not path.exists():
            return []
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            rows = loaded if isinstance(loaded, list) else []
        except (json.JSONDecodeError, OSError):
            rows = []
        if not rows:
            return []
        dispatched = self.dispatch_batch_alerts(rows, max_messages=max_messages)
        any_configured = bool(self.telegram_token or self.slack_url or self.discord_url)
        any_succeeded = any(any(item["results"].values()) for item in dispatched)
        if not any_configured or any_succeeded:
            try:
                path.unlink()
            except OSError:
                pass
        return dispatched

    def _http_post(self, url: str, data: dict) -> bool:
        """Helper for making synchronous HTTP POST requests."""
        try:
            req = urllib.request.Request(
                url,
                data=json.dumps(data).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                return 200 <= resp.status < 300
        except Exception:
            return False
    def _load_telegram_subscribers(self, path: str = None) -> list[str]:
        """Load Telegram subscriber chat IDs from a JSON file.
        The file can be a simple list like ["12345", "67890"] or an object
        {"subscribers": ["12345", "67890"]}. Returns an empty list on any error.
        """
        if path is None:
            # Resolve default path relative to project root (config/telegram_subscribers.json)
            base_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
            path = os.path.join(base_dir, "config", "telegram_subscribers.json")
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    return [str(item) for item in data]
                if isinstance(data, dict) and "subscribers" in data:
                    return [str(item) for item in data["subscribers"]]
        except Exception:
            return []
