"""
common.py - code shared by the server and every client.

Contents
  1. Protocol constants (ports, timeouts, limits)
  2. Message framing over TCP  (4-byte length prefix + UTF-8 JSON body)
  3. Timestamped logging        (console + log file)
  4. Small helpers               (Bangla digits, money format, LAN IP discovery)

Only the Python standard library is used. The networking is plain `socket`.
"""
from __future__ import annotations

import atexit
import json
import logging
import logging.handlers
import os
import queue
import socket
import struct
import sys
import time
from pathlib import Path

# ----------------------------------------------------------------------------
# 1. Protocol constants
# ----------------------------------------------------------------------------
PROTOCOL_VERSION = 2            # v2: auctions, trades, fair dice, spectators, room password
DEFAULT_PORT = 5050             # TCP game port
DISCOVERY_PORT = 5051           # UDP port for LAN server discovery (server: --discovery-port)
DISCOVERY_MAGIC = b"DHONI_DISCOVER_V1"   # discovery packet format (independent of PROTOCOL_VERSION)

MAX_FRAME_BYTES = 64 * 1024     # reject any frame bigger than this (protects memory)
HEARTBEAT_INTERVAL = 5.0        # server sends PING every N seconds
HEARTBEAT_TIMEOUT = 15.0        # no data for N seconds  ->  connection is dead
ACK_TIMEOUT = 5.0               # client warns if a command is not acknowledged in N s
RECONNECT_GRACE = 180.0         # seat is held this long for a disconnected player
DISCONNECTED_TURN_WAIT = 20.0   # a disconnected player's turn is auto-played after N s
RATE_LIMIT_MSGS = 20            # max messages per client ...
RATE_LIMIT_WINDOW = 1.0         # ... per this many seconds
MAX_TRADE_TILES = 28            # a trade list longer than this is a malformed request
SAVE_MIN_INTERVAL = 2.0         # autosave writes at most once every N seconds
STATS_INTERVAL = 30             # default seconds between server STATS log lines

# ---- where files live ------------------------------------------------------------
# Normal run: everything is next to this file.
# PyInstaller .exe ("frozen"): read-only resources (data/) are unpacked into a temp
# folder sys._MEIPASS, but logs, saves and session tokens must go to a WRITABLE
# folder that survives restarts: the folder that contains the .exe.
FROZEN = bool(getattr(sys, "frozen", False))
if FROZEN and hasattr(sys, "_MEIPASS"):
    ROOT = Path(sys._MEIPASS)                          # read-only bundle (data/)
else:
    ROOT = Path(__file__).resolve().parent
APP_DIR = Path(sys.executable).resolve().parent if FROZEN else ROOT    # writable
DATA_FILE = ROOT / "data" / "game_data.json"
LOG_DIR = APP_DIR / "logs"
SAVE_DIR = APP_DIR / "saves"

# Message types (the application-level protocol). See docs/PROJECT_GUIDE.md and docs/PROTOCOL.md.
C2S_TYPES = {
    "HELLO", "BYE", "PING", "PONG", "CHAT", "STATE_REQ", "START",
    "ROLL", "BUY", "DECLINE", "END_TURN", "BUILD", "SELL_HOUSE",
    "MORTGAGE", "UNMORTGAGE", "PAY_BAIL", "USE_CARD", "BANKRUPT",
    # v2
    "BID", "PASS_AUCTION", "TRADE_OFFER", "TRADE_ACCEPT", "TRADE_REJECT", "TRADE_CANCEL",
}
S2C_TYPES = {
    "WELCOME", "OK", "ERROR", "STATE", "EVENT", "CHAT", "PING", "PONG",
    "GAME_OVER", "KICK",
}
QUIET_TYPES = {"PING", "PONG"}   # logged only with --verbose (they are very frequent)


class ProtocolError(Exception):
    """The peer sent something that breaks the protocol (bad length, bad JSON...)."""


# ----------------------------------------------------------------------------
# 2. Framing
#
# TCP is a byte STREAM, not a message stream: one send() may arrive as several
# recv() pieces, or two sends may arrive glued together. So every message is
# framed as:
#
#     +----------------------+-------------------------------+
#     | length (4 bytes, BE) |  JSON body (length bytes)     |
#     +----------------------+-------------------------------+
#
# The receiver first reads exactly 4 bytes, then exactly `length` bytes.
# ----------------------------------------------------------------------------
_HEADER = struct.Struct("!I")    # network byte order (big-endian) unsigned int


def encode_frame(msg: dict) -> bytes:
    body = json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(body) > MAX_FRAME_BYTES:
        raise ProtocolError(f"outgoing frame too large ({len(body)} bytes)")
    return _HEADER.pack(len(body)) + body


def recv_exact(sock: socket.socket, n: int) -> bytes:
    """Read exactly n bytes or raise ConnectionError if the peer closes."""
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("connection closed by peer")
        buf += chunk
    return bytes(buf)


def recv_frame(sock: socket.socket) -> tuple[dict, int]:
    """Block until one complete message arrives. Returns (message, total_bytes)."""
    (length,) = _HEADER.unpack(recv_exact(sock, _HEADER.size))
    if length == 0 or length > MAX_FRAME_BYTES:
        raise ProtocolError(f"invalid frame length {length}")
    body = recv_exact(sock, length)
    try:
        msg = json.loads(body.decode("utf-8"))
    except (ValueError, RecursionError) as e:
        raise ProtocolError(f"malformed JSON body: {e}") from None
    if not isinstance(msg, dict) or not isinstance(msg.get("type"), str):
        raise ProtocolError("message must be a JSON object with a string 'type'")
    if not isinstance(msg.get("data", {}), dict):
        raise ProtocolError("'data' must be a JSON object")
    for field in ("seq", "ref"):
        if field in msg and (type(msg[field]) is not int or not 0 <= msg[field] < 2**63):
            raise ProtocolError(f"invalid {field}")
    # Escaped lone surrogates in otherwise-valid JSON cannot be forwarded as UTF-8.
    if b"\\u" in body:
        try:
            json.dumps(msg, ensure_ascii=False).encode("utf-8")
        except (UnicodeError, RecursionError):
            raise ProtocolError("invalid Unicode or nesting") from None
    msg.setdefault("data", {})
    return msg, length + _HEADER.size


def action_data(cmd, data, state):
    """Bind a click to the decision on screen. Older v2 snapshots still work."""
    if not state or ("roll_no" not in state and not state.get("trade")):
        return data
    if cmd in ("TRADE_ACCEPT", "TRADE_REJECT", "TRADE_CANCEL"):
        return {**(data or {}), "trade_id": (state.get("trade") or {}).get("id")}
    if "roll_no" in state and cmd not in ("START", "BANKRUPT"):
        return {**(data or {}), "play": [state.get("round"), state.get("current"), state["roll_no"]]}
    return data


def make_msg(mtype: str, seq: int, data: dict | None = None, ref: int | None = None) -> dict:
    msg = {"v": PROTOCOL_VERSION, "type": mtype, "seq": seq,
           "ts": round(time.time(), 3), "data": data or {}}
    if ref is not None:
        msg["ref"] = ref
    return msg


def describe(msg: dict, nbytes: int | None = None) -> str:
    """One-line human summary of a message for the logs."""
    parts = [f"{msg.get('type')} #{msg.get('seq')}"]
    if "ref" in msg:
        parts.append(f"ref=#{msg['ref']}")
    data = msg.get("data") or {}
    keys = [k for k in ("tile", "name", "code", "text", "cmd", "amount", "to") if k in data]
    if msg.get("type") == "STATE":
        keys.extend(k for k in ("version", "state", "round", "current", "phase") if k in data)
    for k in keys:
        v = "".join(ch if ch.isprintable() else " " for ch in str(data[k])[:40])
        parts.append(f"{k}={v}")
    if nbytes is not None:
        parts.append(f"({nbytes} B)")
    return " ".join(parts)


# ----------------------------------------------------------------------------
# 3. Logging: "2026-12-15 14:03:22.123 | INFO  | SERVER | message"
# ----------------------------------------------------------------------------
_COLORS = {"DEBUG": "\033[90m", "INFO": "\033[0m", "WARNING": "\033[33m",
           "ERROR": "\033[31m", "CRITICAL": "\033[41m"}


class _ConsoleFormatter(logging.Formatter):
    def __init__(self, fmt, datefmt, color):
        super().__init__(fmt, datefmt)
        self.color = color

    def format(self, record):
        line = super().format(record)
        if self.color:
            return f"{_COLORS.get(record.levelname, '')}{line}\033[0m"
        return line


def setup_console_utf8():
    """Make Bangla text and ANSI colours work on Windows consoles."""
    if os.name == "nt" and sys.stderr and sys.stderr.isatty():
        os.system("")                     # enables ANSI escape processing on Windows 10+
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def make_logger(role: str, verbose: bool = False, logfile_tag: str | None = None,
                color: bool = True) -> logging.Logger:
    """Timestamped logger that writes to the console AND to logs/<role>_<tag>_<time>.log

    Logging is NON-BLOCKING: network threads only put records in a queue and a
    background thread writes them. (A blocked console - e.g. someone clicked in
    a Windows console window - must never freeze the server while it holds a lock.)
    """
    setup_console_utf8()
    logger = logging.getLogger(f"dhoni.{role}.{logfile_tag or ''}")
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    logger.handlers.clear()
    handlers = []
    fmt = f"%(asctime)s.%(msecs)03d | %(levelname)-5s | {role:<6} | %(message)s"
    datefmt = "%Y-%m-%d %H:%M:%S"

    if sys.stderr is not None:                    # None under pythonw / a --windowed exe
        console = logging.StreamHandler(sys.stderr)
        console.setLevel(logging.DEBUG if verbose else logging.INFO)
        is_tty = getattr(sys.stderr, "isatty", lambda: False)()
        console.setFormatter(_ConsoleFormatter(fmt, datefmt, color and is_tty))
        handlers.append(console)

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    safe_tag = "".join(ch for ch in (logfile_tag or "") if ch.isalnum() or ch in "-_")
    name = f"{role.lower()}{'_' + safe_tag if safe_tag else ''}_{stamp}.log"
    fileh = logging.FileHandler(LOG_DIR / name, encoding="utf-8")
    fileh.setLevel(logging.DEBUG)                 # the file always gets everything
    fileh.setFormatter(logging.Formatter(fmt, datefmt))
    handlers.append(fileh)

    q: queue.Queue = queue.Queue(-1)
    qh = logging.handlers.QueueHandler(q)
    qh.setLevel(logging.DEBUG)
    logger.addHandler(qh)
    listener = logging.handlers.QueueListener(q, *handlers, respect_handler_level=True)
    listener.start()
    atexit.register(listener.stop)           # flush remaining lines on exit
    return logger


# ----------------------------------------------------------------------------
# 4. Helpers
# ----------------------------------------------------------------------------
_BN_DIGITS = str.maketrans("0123456789", "০১২৩৪৫৬৭৮৯")


def bn_digits(value) -> str:
    return str(value).translate(_BN_DIGITS)


def taka(amount: int, lang: str = "bn") -> str:
    """1500 -> '৳১,৫০০' (bn) or 'Tk 1,500' (en)."""
    sign = "-" if amount < 0 else ""
    text = f"{abs(int(amount)):,}"
    return f"{sign}৳{bn_digits(text)}" if lang == "bn" else f"{sign}Tk {text}"


def load_game_data(path: Path = DATA_FILE) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def get_lan_ips() -> list[str]:
    """IPv4 addresses of this machine that other LAN devices can use to reach us."""
    primary, others = None, set()
    try:  # the address used for the default route = usually the Wi-Fi/LAN adapter
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))           # UDP connect sends no packet
        primary = s.getsockname()[0]
        s.close()
    except OSError:
        pass
    try:
        others.update(socket.gethostbyname_ex(socket.gethostname())[2])
    except OSError:
        pass
    ordered = ([primary] if primary else []) + sorted(others - {primary})
    return [ip for ip in ordered if not ip.startswith("127.")]
