"""
telegram_logger.py
------------------
Captures all print() output during a bot run and sends it to a Telegram chat.

Usage (already wired into run_live_bot.py):
    Just set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in your environment
    (or in a .env file) and you're done.

Environment variables:
    TELEGRAM_BOT_TOKEN  - Bot token from @BotFather  (e.g. "123456:ABC-...")
    TELEGRAM_CHAT_ID    - Chat / channel ID to send to (e.g. "-1001234567890")
    TELEGRAM_ENABLED    - Set to "false" to silence Telegram without removing code (default: true)

The message is split automatically if it exceeds Telegram's 4096-char limit.
"""

import io
import os
import sys
import textwrap
import urllib.request
import urllib.parse
import urllib.error
import json
from contextlib import contextmanager
import ssl


TELEGRAM_BOT_TOKEN = "8007460916:AAEwvqSW5jg-ombyXTcCmDJm4qwIgWDRtoY"
TELEGRAM_CHAT_ID   = "5189623480"
TELEGRAM_ENABLED   = os.environ.get("TELEGRAM_ENABLED", "true").lower() != "false"

_MAX_MSG_LEN = 4096  # Telegram hard limit


def _send_text(text: str) -> None:
    """Send a single text message (≤4096 chars) via Bot API."""
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print(
            "[telegram_logger] WARNING: TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID not set. "
            "Message not sent.",
            file=sys.__stderr__,
        )
        return

    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = json.dumps({
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text,
        "parse_mode": "HTML",          # use <pre> tags for monospace output
        "disable_notification": False,
    }).encode("utf-8")

    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
    try:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        with urllib.request.urlopen(req, timeout=15, context=ctx) as resp:
            resp.read()
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        print(f"[telegram_logger] HTTP {e.code}: {body}", file=sys.__stderr__)
    except Exception as exc:
        print(f"[telegram_logger] Failed to send message: {exc}", file=sys.__stderr__)


def send_to_telegram(text: str, header: str = "") -> None:
    """
    Send `text` to Telegram, splitting into chunks if needed.
    Wraps content in <pre>…</pre> for monospace formatting.
    `header` is prepended to the first chunk only (plain text, not monospaced).
    """
    if not TELEGRAM_ENABLED:
        return

    # Escape HTML special chars so <pre> doesn't break
    def _esc(s: str) -> str:
        return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    escaped = _esc(text)

    # Wrap in <pre> blocks and split
    pre_open, pre_close = "<pre>", "</pre>"
    overhead = len(pre_open) + len(pre_close)

    # First chunk may have a header
    first_header = (header + "\n") if header else ""
    max_content_first = _MAX_MSG_LEN - overhead - len(first_header)
    max_content_rest  = _MAX_MSG_LEN - overhead

    chunks = []
    remaining = escaped
    first = True
    while remaining:
        limit = max_content_first if first else max_content_rest
        chunk, remaining = remaining[:limit], remaining[limit:]
        if first:
            chunks.append(first_header + pre_open + chunk + pre_close)
            first = False
        else:
            chunks.append(pre_open + chunk + pre_close)

    for chunk in chunks:
        _send_text(chunk)


class _TeeStream(io.TextIOBase):
    """Writes to both the original stdout and an internal buffer."""

    def __init__(self, original_stream):
        self._original = original_stream
        self._buffer   = io.StringIO()

    def write(self, s: str) -> int:
        self._original.write(s)
        self._original.flush()
        self._buffer.write(s)
        return len(s)

    def flush(self):
        self._original.flush()
        self._buffer.flush()

    def getvalue(self) -> str:
        return self._buffer.getvalue()


@contextmanager
def capture_and_send(label: str = ""):
    """
    Context manager: captures all print() output inside the block and sends
    it to Telegram when the block exits (even on error).

    Example:
        with capture_and_send("15:58 run"):
            run_at_1558()
    """
    tee = _TeeStream(sys.stdout)
    sys.stdout = tee
    try:
        yield
    except Exception as exc:
        # Re-print the exception so it appears in the captured output too
        import traceback
        print(f"\n[ERROR] {exc}")
        traceback.print_exc()
        raise
    finally:
        sys.stdout = tee._original          # restore stdout first
        captured = tee.getvalue().strip()
        if captured:
            send_to_telegram(captured, header=f"🤖 <b>{label}</b>" if label else "")
