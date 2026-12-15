"""
server.py - authoritative game server for ধনী হবার মজার খেলা (protocol v2).

    python server.py --host 0.0.0.0 --port 5050
    python server.py --password ruposhi --save game.json          # locked room + autosave
    python server.py --load game.json                             # resume after a crash

Threads
  main            accept() loop: one ClientConn per TCP connection
  rx-<addr>       per client: blocking recv_frame() -> Server.handle()
  tx-<addr>       per client: takes frames from an outgoing queue -> sendall()
                  (a slow or dead client can never block the others)
  monitor         every 0.5 s: heartbeats (PING), dead-connection detection,
                  turn timeouts, auction timer, reconnect-grace expiry,
                  periodic STATS log line, autosave
  discovery       UDP: answers LAN "is there a server?" broadcasts

The game state is protected by ONE lock (self.lock). Every command is
validated and applied while holding it, so two players pressing a button at
the same moment are processed one after the other, never interleaved.
Rule: no socket or disk I/O while holding the lock - we only put messages in
the per-client queues (the tx threads do the actual sending) and copy the save
data (the file is written after the lock is released).

v2 additions: BID / PASS_AUCTION / TRADE_* commands, request validation
(BAD_REQUEST), room password (BAD_PASSWORD), spectators, commit-reveal fair
dice (fairdice.py), autosave + crash recovery (--save / --load), server-side
auction timer, network statistics, configurable discovery port.
"""
from __future__ import annotations

import argparse
import hmac
import json
import math
import os
import queue
import secrets
import socket
import threading
import time
from collections import OrderedDict, deque
from datetime import datetime
from pathlib import Path

from common import (DEFAULT_PORT, DISCONNECTED_TURN_WAIT, DISCOVERY_MAGIC, DISCOVERY_PORT,
                    HEARTBEAT_INTERVAL, HEARTBEAT_TIMEOUT, MAX_TRADE_TILES, PROTOCOL_VERSION,
                    QUIET_TYPES, RATE_LIMIT_MSGS, RATE_LIMIT_WINDOW, RECONNECT_GRACE, SAVE_DIR,
                    SAVE_MIN_INTERVAL, STATS_INTERVAL, ProtocolError, describe, encode_frame,
                    get_lan_ips, load_game_data, make_logger, make_msg, recv_frame,
                    setup_console_utf8)
from engine import Game, GameError
from fairdice import FairDice, sanitize_nonce

_CLOSE = object()       # sentinel put in a send queue: "flush, then close"
MONITOR_TICK = 0.5      # seconds between monitor runs (timer precision)
DEDUPE_KEEP = 32        # remembered replies per player (for retransmitted requests)
BAD_PASSWORD_DELAY = 0.5   # slows down password guessing (sleeps in that client's rx thread only)
SAVE_FORMAT = "dhoni-save"
SAVE_FORMAT_VERSION = 1
_REQUIRED = object()


class BadRequest(Exception):
    """A request whose JSON fields have the wrong type -> ERROR BAD_REQUEST."""


def _is_int(v) -> bool:
    # JSON true/false arrive as Python bool, and bool is a subclass of int:
    # without this check {"amount": true} would be accepted as a bid of 1.
    return isinstance(v, int) and not isinstance(v, bool)


def _int_field(data: dict, key: str, default=_REQUIRED) -> int:
    v = data.get(key)
    if v is None:
        if default is _REQUIRED:
            raise BadRequest(f"'{key}' is required")
        return default
    if not _is_int(v):
        raise BadRequest(f"'{key}' must be an integer")
    return v


def _tile_list(data: dict, key: str) -> list:
    v = data.get(key)
    if v is None:
        return []
    if not isinstance(v, list) or len(v) > MAX_TRADE_TILES or not all(_is_int(t) for t in v):
        raise BadRequest(f"'{key}' must be a list of at most {MAX_TRADE_TILES} square numbers")
    return list(v)


def _detached(obj):
    """Deep copy through JSON. Broadcast data is serialised later by the tx threads
    WITHOUT the game lock, so it must never share a dict/list the engine may still change."""
    return json.loads(json.dumps(obj, ensure_ascii=False))


def resolve_save_path(name: str | None) -> Path | None:
    """A bare file name ("game.json") goes into the saves/ folder; a path is used as given."""
    if not name:
        return None
    p = Path(name)
    if not p.is_absolute() and p.parent == Path("."):
        p = SAVE_DIR / p
    return p.resolve()


class ClientConn:
    """One TCP connection (one laptop). A reconnecting player gets a NEW ClientConn."""

    def __init__(self, server: "Server", sock: socket.socket, addr):
        self.server, self.sock, self.addr = server, sock, addr
        self.label = f"{addr[0]}:{addr[1]}"
        self.outq: queue.Queue = queue.Queue(maxsize=1000)
        self.pid: int | None = None
        self.spectator = False
        self.name = "?"
        self.cid = None                    # client-process id, for duplicate detection
        self.alive = True
        self.last_seen = time.monotonic()
        self.last_ping = 0.0
        self.rtt_ms: float | None = None
        self.recent = deque()              # arrival times, for rate limiting
        # traffic counters: *_in only written by the rx thread, *_out only by the tx thread
        self.msgs_in = self.msgs_out = self.bytes_in = self.bytes_out = 0
        self._seq = 0
        self._lock = threading.Lock()

    @property
    def joined(self) -> bool:
        return self.pid is not None or self.spectator

    @property
    def who(self) -> str:
        if self.pid:
            return f"{self.name}@{self.label}"
        if self.spectator:
            return f"{self.name}[spectator]@{self.label}"
        return self.label

    def start(self):
        threading.Thread(target=self._reader, name=f"rx-{self.label}", daemon=True).start()
        threading.Thread(target=self._writer, name=f"tx-{self.label}", daemon=True).start()

    def send(self, mtype: str, data: dict | None = None, ref: int | None = None) -> dict | None:
        with self._lock:
            if not self.alive:
                return None
            self._seq += 1
            msg = make_msg(mtype, self._seq, data, ref)
        try:
            self.outq.put_nowait(msg)
        except queue.Full:
            self.close("send queue overflow (client too slow)")
        return msg

    def send_raw(self, msg: dict):
        """Re-send an already-built message (used for duplicate replies)."""
        try:
            self.outq.put_nowait(msg)
        except queue.Full:
            self.close("send queue overflow (client too slow)")

    def close_after_flush(self, reason: str):
        try:
            self.outq.put_nowait((_CLOSE, reason))
        except queue.Full:
            self.close(reason)

    def _writer(self):
        log = self.server.log
        while True:
            item = self.outq.get()
            if item is None:
                return
            if isinstance(item, tuple) and item[0] is _CLOSE:
                self.close(item[1])
                return
            try:
                raw = encode_frame(item)
            except ProtocolError as e:              # e.g. a frame over 64 KB: skip it, keep the link
                log.error(f"SEND  -> {self.who}: {item.get('type')} not sent: {e}")
                continue
            try:
                self.sock.sendall(raw)
            except OSError as e:
                self.close(f"send failed: {e}")
                return
            self.msgs_out += 1
            self.bytes_out += len(raw)
            level = 10 if item["type"] in QUIET_TYPES else 20
            log.log(level, f"SEND -> {self.who:<24} {describe(item, len(raw))}")

    def _reader(self):
        log = self.server.log
        reason = "connection closed by client"
        try:
            while self.alive:
                msg, nbytes = recv_frame(self.sock)
                self.last_seen = time.monotonic()
                self.msgs_in += 1
                self.bytes_in += nbytes
                level = 10 if msg["type"] in QUIET_TYPES else 20
                log.log(level, f"RECV <- {self.who:<24} {describe(msg, nbytes)}")
                if not self._rate_ok():
                    log.warning(f"RATE LIMIT {self.who}: >{RATE_LIMIT_MSGS} msgs/{RATE_LIMIT_WINDOW:.0f}s, dropped")
                    self.send("ERROR", {"code": "RATE_LIMIT", "en": "Too many messages",
                                        "bn": "খুব দ্রুত বার্তা পাঠাচ্ছেন"}, ref=msg.get("seq"))
                    continue
                try:
                    self.server.handle(self, msg)
                except Exception:                     # a bug must not kill the connection
                    log.exception(f"internal error while handling {msg.get('type')} from {self.who}")
                    self.send("ERROR", {"code": "INTERNAL", "en": "Internal server error",
                                        "bn": "সার্ভারে ত্রুটি"}, ref=msg.get("seq"))
        except ProtocolError as e:
            reason = f"protocol error: {e}"
            self.send("ERROR", {"code": "PROTOCOL", "en": str(e), "bn": "প্রোটোকল ত্রুটি"})
            time.sleep(0.2)                  # give the writer a moment to flush it
        except (ConnectionError, OSError) as e:
            if self.alive:
                reason = f"connection lost: {e}"
        finally:
            self.close(reason)

    def _rate_ok(self) -> bool:
        now = time.monotonic()
        self.recent.append(now)
        while self.recent and now - self.recent[0] > RATE_LIMIT_WINDOW:
            self.recent.popleft()
        return len(self.recent) <= RATE_LIMIT_MSGS

    def close(self, reason: str):
        with self._lock:
            if not self.alive:
                return
            self.alive = False
        self.server.log.info(f"CLOSE  {self.who}: {reason}")
        try:
            self.sock.shutdown(socket.SHUT_RDWR)   # wakes up a thread blocked in recv()
        except OSError:
            pass
        self.sock.close()
        try:
            self.outq.put_nowait(None)
        except queue.Full:
            pass
        self.server.on_disconnect(self, reason)


class Server:
    # message type -> engine method; every one is called as method(pid, *args)
    GAME_COMMANDS = {
        "ROLL": "roll", "BUY": "buy", "DECLINE": "decline", "END_TURN": "end_turn",
        "PAY_BAIL": "pay_bail", "USE_CARD": "use_card", "BANKRUPT": "declare_bankruptcy",
        "BUILD": "build", "SELL_HOUSE": "sell_house", "MORTGAGE": "mortgage",
        "UNMORTGAGE": "unmortgage",
        # v2: these may also come from players whose turn it is NOT (the engine checks who may act)
        "BID": "bid", "PASS_AUCTION": "pass_auction",
        "TRADE_OFFER": "propose_trade", "TRADE_ACCEPT": "respond_trade",
        "TRADE_REJECT": "respond_trade", "TRADE_CANCEL": "cancel_trade",
    }
    TILE_COMMANDS = {"BUILD", "SELL_HOUSE", "MORTGAGE", "UNMORTGAGE"}

    def __init__(self, args, log):
        self.args, self.log = args, log
        self.data = load_game_data()
        self.password: str | None = self._arg("password") or None
        self.discovery_port = self._arg("discovery_port") or DISCOVERY_PORT
        self.stats_interval = float(self._arg("stats_interval", STATS_INTERVAL) or 0)
        self.fair = FairDice()                      # every dice roll of the engine comes from here
        self.game = Game(self.data, dice=self.fair.roll, max_rounds=args.max_rounds)
        self._apply_rule_overrides()
        self.lock = threading.RLock()
        self.conns: set[ClientConn] = set()
        self.by_pid: dict[int, ClientConn] = {}
        self.spectators: set[ClientConn] = set()
        self.tokens: dict[str, int] = {}          # session token -> player id
        self.disconnected_at: dict[int, float] = {}
        self.dedupe: dict[int, dict] = {}         # pid -> {"cid", "seq", "replies": {seq: reply}}
        self.host_pid: int | None = None
        self.turn_deadline: float | None = None
        self.auction_deadline: float | None = None
        self._auction_tile = None                 # which auction the deadline belongs to
        self._turn_key = None                     # (current pid, connected) the turn timer was set for
        self.version = 0                          # increases with every state change
        self.running = True
        self.listening = threading.Event()
        self.started = time.monotonic()
        # statistics (F13): totals of closed connections + live per-connection counters
        self._stats_lock = threading.Lock()
        self.closed_totals = {"msgs_in": 0, "msgs_out": 0, "bytes_in": 0, "bytes_out": 0, "conns": 0}
        self._last_stats = time.monotonic()
        # autosave (F11)
        self.save_path = resolve_save_path(self._arg("save") or self._arg("load"))
        self.dirty = False
        self.saves_written = 0
        self._last_save = 0.0
        self._save_io_lock = threading.Lock()     # serialises file writers; NOT the game lock
        if self._arg("load"):
            self._load(resolve_save_path(self._arg("load")))

    def _arg(self, name: str, default=None):
        """Optional CLI value (tests may build args without the v2 options)."""
        return getattr(self.args, name, default)

    def _apply_rule_overrides(self):
        """Put CLI options into the engine's EFFECTIVE rules (data rules + v2 defaults).

        game.rules is what the engine uses and what WELCOME sends, so every client
        sees the real values (e.g. a 3-second auction in a demo)."""
        rules = self.game.rules
        if self.args.cash is not None:
            rules["starting_cash"] = self.args.cash
        if self._arg("auction_seconds") is not None:
            rules["auction_seconds"] = self._arg("auction_seconds")
        self.auction_seconds = float(rules.get("auction_seconds", 15))
        self.auction_extend = float(rules.get("auction_extend_seconds", 6))

    def stop(self):
        self.running = False

    # ----------------------------------------------------------------- network loops
    def serve_forever(self):
        lsock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):            # Windows
            lsock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:                                                  # Linux / macOS
            lsock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        lsock.bind((self.args.host, self.args.port))
        lsock.listen(16)
        self.listen_ip, self.args.port = lsock.getsockname()
        self.listening.set()
        lsock.settimeout(1.0)          # so Ctrl+C works on Windows
        self._log_startup()
        threading.Thread(target=self._monitor, name="monitor", daemon=True).start()
        if not self.args.no_discovery:
            threading.Thread(target=self._discovery, name="discovery", daemon=True).start()
        try:
            while self.running:
                try:
                    sock, addr = lsock.accept()
                except socket.timeout:
                    continue
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)   # small msgs, low latency
                conn = ClientConn(self, sock, addr)
                with self.lock:
                    full = len(self.conns) >= self.args.max_conns
                    if not full:
                        self.conns.add(conn)
                    n = len(self.conns)
                if full:                                      # socket I/O outside the lock
                    self.log.warning(f"REJECT {conn.label}: server full ({n} connections)")
                    try:
                        sock.sendall(encode_frame(make_msg("ERROR", 1, {"code": "SERVER_FULL",
                                     "en": "Server is full", "bn": "সার্ভার পূর্ণ"})))
                    except OSError:
                        pass
                    sock.close()
                    continue
                self.log.info(f"ACCEPT {conn.label}  (open connections: {n})")
                conn.start()
        except KeyboardInterrupt:
            self.log.info("Ctrl+C - shutting down")
        finally:
            self.running = False
            if self.save_path:
                self.save_now("shutdown", force=True)
            with self.lock:
                for c in list(self.conns):
                    c.send("KICK", {"en": "Server shutting down", "bn": "সার্ভার বন্ধ হচ্ছে",
                                    "resumable": bool(self.save_path)})
                    c.close_after_flush("server shutdown")
            time.sleep(0.3)
            lsock.close()
            self.log_stats(final=True)

    def _log_startup(self):
        a = self.args
        self.log.info(f"Server '{a.name}' listening on TCP {a.host}:{a.port} (protocol v{PROTOCOL_VERSION})")
        for ip in (get_lan_ips() if a.host == '0.0.0.0' else []):
            self.log.info(f"  Players on the same network connect to  ->  {ip}:{a.port}")
        self.log.info(f"Heartbeat {HEARTBEAT_INTERVAL:.0f}s / timeout {HEARTBEAT_TIMEOUT:.0f}s, "
                      f"turn timeout {a.turn_timeout}s, reconnect grace {RECONNECT_GRACE:.0f}s, "
                      f"auction {self.auction_seconds:g}s (+{self.auction_extend:g}s per bid)")
        self.log.info(f"Room password: {'ON (room is locked)' if self.password else 'off'}; "
                      f"fair dice: commit-reveal, first commit {self.fair.commit[:16]}...")
        if self.save_path:
            self.log.info(f"Autosave -> {self.save_path} (at most every {SAVE_MIN_INTERVAL:.0f}s)")
        self.log.info(f"STATS every {self.stats_interval:g}s" if self.stats_interval else "STATS log off")

    def _discovery(self):
        """Answer UDP broadcasts so clients can find this server without typing an IP."""
        port = self.discovery_port
        u = None
        try:
            u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            u.bind(("", port))
            u.settimeout(1.0)
        except OSError as e:
            if u is not None:
                u.close()
            self.log.warning(f"UDP discovery disabled (port {port}: {e})")
            return
        self.log.info(f"UDP discovery responder on port {port}")
        try:
            while self.running:
                try:
                    data, addr = u.recvfrom(512)
                except socket.timeout:
                    continue
                except OSError:
                    continue
                if not data.startswith(DISCOVERY_MAGIC):
                    continue
                # The client uses the UDP source as its TCP destination. On a
                # multi-adapter host only advertise an IP that accepts TCP.
                if self.listen_ip != "0.0.0.0":
                    try:
                        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
                            route.connect(addr)  # local route lookup, sends no data
                            if route.getsockname()[0] != self.listen_ip:
                                continue
                    except OSError:
                        continue
                with self.lock:
                    info = {"name": self.args.name, "port": self.args.port, "version": PROTOCOL_VERSION,
                            "state": self.game.state, "players": len(self.game.players),
                            "max": self.game.rules["max_players"], "locked": bool(self.password)}
                try:
                    u.sendto(json.dumps(info).encode("utf-8"), addr)
                except OSError as e:
                    self.log.warning(f"UDP    discovery reply to {addr[0]}:{addr[1]} failed: {e}")
                    continue
                self.log.info(f"UDP    discovery request from {addr[0]}:{addr[1]} -> answered"
                              f"{' (locked)' if self.password else ''}")
        finally:
            u.close()

    def _monitor(self):
        while self.running:
            time.sleep(MONITOR_TICK)
            try:
                self._monitor_tick()
            except Exception:
                self.log.exception("monitor error")

    def _monitor_tick(self):
        now = time.monotonic()
        for c in list(self.conns):                         # --- heartbeats
            silent = now - c.last_seen
            if silent > HEARTBEAT_TIMEOUT:
                self.log.warning(f"HEARTBEAT timeout: {c.who} silent for {silent:.1f}s")
                c.close(f"heartbeat timeout ({silent:.0f}s without data)")
            elif now - c.last_ping >= HEARTBEAT_INTERVAL:
                c.last_ping = now
                c.send("PING", {"t": time.time()})
        with self.lock:
            self._game_timers(now)
        if self.stats_interval and now - self._last_stats >= self.stats_interval:
            self._last_stats = now
            self.log_stats()
        if self.save_path and self.dirty and now - self._last_save >= SAVE_MIN_INTERVAL:
            self.save_now("autosave")

    def _game_timers(self, now: float):
        """Reconnect grace, auction timer and turn timer (caller holds self.lock)."""
        g = self.game
        if g.state != "playing":
            return
        for pid, t0 in list(self.disconnected_at.items()):   # --- reconnect grace
            if pid not in g.players or g.players[pid].bankrupt:
                del self.disconnected_at[pid]
                continue
            if now - t0 > RECONNECT_GRACE and g.state == "playing":
                self.log.warning(f"GRACE  expired for {g.players[pid].name}: removed from game")
                del self.disconnected_at[pid]
                try:
                    self._publish(self._engine(lambda p=pid: g.declare_bankruptcy(p)))
                except GameError as e:
                    self.log.warning(f"GRACE  could not remove player #{pid}: {e.code}")
        if g.state != "playing":
            return
        if self.auction_deadline is not None and now >= self.auction_deadline:   # --- auction timer
            if g.phase == "auction":
                self.log.info(f"AUCTION time is up (tile {self._auction_tile}): closing the auction")
                try:
                    events = self._engine(g.close_auction)
                except GameError as e:
                    self.log.warning(f"AUCTION close failed: {e.code} ({e.en}); retrying later")
                    self.auction_deadline = now + self.auction_seconds
                    return
                self._publish(events)
            else:
                self.auction_deadline = None
        if self.turn_deadline and now > self.turn_deadline and g.phase != "auction":
            pid = g.current_pid()                            # --- turn timeout
            self.log.warning(f"TURN   timeout for {g.players[pid].name}: auto-playing the turn")
            try:
                events = self._engine(lambda: g.auto_finish_turn(pid))
            except GameError as e:
                self.log.warning(f"TURN   auto-play failed: {e.code} ({e.en})")
                events = []
            events.insert(0, {"kind": "timeout",
                              "bn": f"{g.players[pid].name}-এর সময় শেষ — স্বয়ংক্রিয় চাল",
                              "en": f"{g.players[pid].name} ran out of time - turn auto-played"})
            self._publish(events, actor=pid)      # actor=pid: the turn timer restarts in any case

    # ----------------------------------------------------------------- message handling
    def handle(self, conn: ClientConn, msg: dict):
        mtype, seq = msg["type"], msg.get("seq")
        data = msg.get("data") or {}

        if mtype == "PING":
            conn.send("PONG", {"t": data.get("t")}, ref=seq)
            return
        if mtype == "PONG":
            t = data.get("t")
            if type(t) in (int, float) and 0 < t < 1e12:
                conn.rtt_ms = (time.time() - t) * 1000
                self.log.debug(f"RTT    {conn.who}: {conn.rtt_ms:.1f} ms")
            return
        if mtype == "HELLO":
            self._hello(conn, msg)
            return
        if not conn.joined:
            conn.send("ERROR", {"code": "NOT_JOINED", "en": "Send HELLO first",
                                "bn": "আগে HELLO পাঠান"}, ref=seq)
            return
        if mtype == "BYE":
            conn.send("OK", {"cmd": "BYE"}, ref=seq)
            conn.close_after_flush("client said BYE")
            return
        if mtype == "CHAT":
            self._chat(conn, data, seq)
            return
        if mtype == "STATE_REQ":
            with self.lock:
                conn.send("STATE", self._state(), ref=seq)
            return
        if mtype == "START" or mtype in self.GAME_COMMANDS:
            if conn.spectator:                    # spectators may watch and chat, never act
                self.log.info(f"REJECT {conn.who} {mtype}: SPECTATOR")
                conn.send("ERROR", {"code": "SPECTATOR", "en": "Spectators cannot play",
                                    "bn": "দর্শক খেলায় অংশ নিতে পারেন না", "cmd": mtype}, ref=seq)
                return
            if mtype == "START":
                self._command(conn, msg, lambda: self._start(conn))
                return
            try:
                extra = self._parse_args(mtype, data)
            except BadRequest as e:
                self.log.info(f"REJECT {conn.who} {mtype}: BAD_REQUEST ({e})")
                conn.send("ERROR", {"code": "BAD_REQUEST", "en": f"Malformed request: {e}",
                                    "bn": "অনুরোধের তথ্য ভুল", "cmd": mtype}, ref=seq)
                return
            method, pid = self.GAME_COMMANDS[mtype], conn.pid
            nonce = sanitize_nonce(data.get("nonce")) if mtype == "ROLL" else ""
            self._command(conn, msg, lambda: getattr(self.game, method)(pid, *extra), nonce=nonce)
            return
        conn.send("ERROR", {"code": "UNKNOWN_TYPE", "en": f"Unknown message type {mtype}",
                            "bn": "অজানা বার্তা"}, ref=seq)

    def _parse_args(self, mtype: str, data: dict) -> tuple:
        """Check JSON types BEFORE the engine sees them (raises BadRequest)."""
        if mtype in self.TILE_COMMANDS:
            return (_int_field(data, "tile"),)
        if mtype == "BID":
            return (_int_field(data, "amount"),)
        if mtype == "TRADE_OFFER":
            return (_int_field(data, "to"), _tile_list(data, "give_tiles"), _int_field(data, "give_cash", 0),
                    _tile_list(data, "want_tiles"), _int_field(data, "want_cash", 0))
        if mtype == "TRADE_ACCEPT":
            return (True,)
        if mtype == "TRADE_REJECT":
            return (False,)
        return ()

    def _chat(self, conn: ClientConn, data: dict, seq):
        text = " ".join(str(data.get("text", ""))[:200].split())
        conn.send("OK", {"cmd": "CHAT"}, ref=seq)
        if not text:
            return
        name = f"{conn.name} (দর্শক)" if conn.spectator else conn.name
        with self.lock:
            self._broadcast("CHAT", {"from": conn.pid, "name": name, "text": text,
                                     "spectator": conn.spectator})

    def _engine(self, action, nonce: str = "") -> list[dict]:
        """Run one engine action with fair dice (caller holds self.lock).

        begin() binds the player's nonce to the committed seed; if the action
        rolled dice, the seed is revealed in a dice_proof event and replaced.
        If the action raises (illegal move), nothing is revealed: the seed is
        still secret and simply serves the next command.
        """
        self.fair.begin(nonce)
        events = list(action())
        proof = self.fair.reveal_if_used()
        if proof:
            events.append({"kind": "dice_proof", "bn": "ন্যায্য ছক্কা: বীজ প্রকাশ করা হলো",
                           "en": "Fair dice: seed revealed", **proof})
        return events

    def _command(self, conn: ClientConn, msg: dict, action, nonce: str = ""):
        """Run one game command: duplicate check -> validate+apply -> ACK -> broadcast."""
        seq, mtype = msg.get("seq"), msg["type"]
        with self.lock:
            # A reconnect may have replaced the socket while this command waited.
            if not self.running or not conn.alive or self.by_pid.get(conn.pid) is not conn:
                return
            if self._replay_duplicate(conn, seq):
                return
            try:
                now = time.monotonic()
                if any(t is not None and now >= t for t in (self.turn_deadline, self.auction_deadline)):
                    self._game_timers(now)
                g = self.game
                data = msg.get("data") or {}
                if "trade_id" in data and (not g.trade or data["trade_id"] != g.trade["id"]):
                    raise GameError("STALE_TRADE", "The offer changed", "প্রস্তাব বদলেছে। আবার দেখে নিন।")
                if "play" in data and data["play"] != [g.round, g.current_pid(), g.roll_no]:
                    raise GameError("STALE_PLAY", "The turn changed", "চাল বদলে গেছে। আবার দেখে নিন।")
                events = self._engine(action, nonce)
            except GameError as e:
                reply = conn.send("ERROR", {"code": e.code, "en": e.en, "bn": e.bn, "cmd": mtype}, ref=seq)
                self.log.info(f"REJECT {conn.who} {mtype}: {e.code} ({e.en})")
                events = None
            else:
                reply = conn.send("OK", {"cmd": mtype}, ref=seq)
                self.log.info(f"ACCEPT {conn.who} {mtype}")
            self._remember_reply(conn, seq, reply)
            if events is not None:
                if mtype == "BID" and self.auction_deadline is not None and self.game.phase == "auction":
                    # every accepted bid gives the others at least auction_extend seconds to answer
                    self.auction_deadline = max(self.auction_deadline,
                                                time.monotonic() + self.auction_extend)
                self._publish(events, actor=conn.pid)

    def _replay_duplicate(self, conn: ClientConn, seq) -> bool:
        """At-most-once execution: a retransmitted request is answered from memory."""
        d = self.dedupe.get(conn.pid)
        if not (conn.cid and d and d["cid"] == conn.cid and isinstance(seq, int) and seq <= d["seq"]):
            return False
        reply = d["replies"].get(seq)
        if reply is not None:
            self.log.warning(f"DUP    {conn.who} re-sent #{seq} (already processed) -> replaying reply")
            conn.send_raw(reply)
        else:
            self.log.warning(f"DUP    {conn.who} re-sent #{seq} (old request, reply forgotten) -> ignored")
        return True

    def _remember_reply(self, conn: ClientConn, seq, reply):
        if not isinstance(seq, int) or reply is None:
            return
        d = self.dedupe.get(conn.pid)
        if d is None or d["cid"] != conn.cid:
            d = self.dedupe[conn.pid] = {"cid": conn.cid, "seq": seq, "replies": OrderedDict()}
        d["seq"] = max(d["seq"], seq)
        d["replies"][seq] = reply
        while len(d["replies"]) > DEDUPE_KEEP:
            d["replies"].popitem(last=False)

    def _start(self, conn: ClientConn):
        if conn.pid != self.host_pid:
            raise GameError("NOT_HOST", "Only the room host can start the game",
                            "শুধু রুমের হোস্ট খেলা শুরু করতে পারেন")
        return self.game.start()

    def _password_ok(self, given) -> bool:
        if not isinstance(given, str):
            given = ""
        # compare_digest needs the same time whether the 1st or the last character
        # is wrong, so the password cannot be guessed letter by letter from timing.
        return hmac.compare_digest(given.encode("utf-8"), self.password.encode("utf-8"))

    def _hello(self, conn: ClientConn, msg: dict):
        data, seq = msg.get("data") or {}, msg.get("seq")
        if conn.joined:
            conn.send("ERROR", {"code": "BAD_REQUEST", "en": "Already joined on this connection",
                                "bn": "এই সংযোগে আগেই যোগ দিয়েছেন"}, ref=seq)
            return
        if data.get("version") != PROTOCOL_VERSION:
            conn.send("ERROR", {"code": "BAD_VERSION", "en": f"Server speaks protocol v{PROTOCOL_VERSION}",
                                "bn": "প্রোটোকল সংস্করণ মেলেনি"}, ref=seq)
            conn.close_after_flush("protocol version mismatch")
            return
        if self.password is not None and not self._password_ok(data.get("password")):
            self.log.warning(f"AUTH   {conn.label}: wrong room password - refused")
            time.sleep(BAD_PASSWORD_DELAY)            # rx thread of THIS client only; no lock held
            conn.send("ERROR", {"code": "BAD_PASSWORD", "en": "Wrong room password",
                                "bn": "রুমের পাসওয়ার্ড ভুল"}, ref=seq)
            conn.close_after_flush("wrong room password")
            return
        raw_name = data.get("name")
        name = " ".join(raw_name.split())[:16] if isinstance(raw_name, str) else ""
        token = data.get("token") if isinstance(data.get("token"), str) else None
        with self.lock:
            if data.get("spectate") is True:
                self._join_spectator(conn, name, data.get("cid"), seq)
                return
            g = self.game
            # ---- reconnect with a saved session token
            if token in self.tokens and self.tokens[token] in g.players:
                pid = self.tokens[token]
                if not g.players[pid].bankrupt and name.casefold() == g.players[pid].name.casefold():
                    old = self.by_pid.get(pid)
                    if old is not None and old is not conn:
                        old.pid = None                      # detach first, then drop it
                        old.send("KICK", {"replaced": True, "en": "Seat resumed on another connection",
                                          "bn": "অন্য সংযোগ থেকে এই আসনে যোগ দেওয়া হয়েছে।"})
                        old.close_after_flush("replaced by a newer connection")
                    conn.pid, conn.name, conn.cid = pid, g.players[pid].name, data.get("cid")
                    self.by_pid[pid] = conn
                    self.disconnected_at.pop(pid, None)
                    g.set_connected(pid, True)
                    self.log.info(f"RECONNECT {conn.who} resumed seat of player #{pid}")
                    conn.send("WELCOME", self._welcome(pid, token, reconnected=True), ref=seq)
                    self._publish([{"kind": "reconnect", "bn": f"{conn.name} আবার যুক্ত হয়েছেন",
                                    "en": f"{conn.name} reconnected"}])
                    return
            # ---- new player
            if g.state != "lobby":
                conn.send("ERROR", {"code": "GAME_STARTED", "en": "Game already started",
                                    "bn": "খেলা ইতিমধ্যে শুরু হয়েছে"}, ref=seq)
                conn.close_after_flush("joined after game start")
                return
            if not name or any(p.name.lower() == name.lower() for p in g.players.values()):
                conn.send("ERROR", {"code": "BAD_NAME", "en": "Name empty or already taken",
                                    "bn": "নাম খালি বা ইতিমধ্যে নেওয়া"}, ref=seq)
                return
            try:
                pid = g.add_player(name)
            except GameError as e:
                conn.send("ERROR", {"code": e.code, "en": e.en, "bn": e.bn}, ref=seq)
                conn.close_after_flush(e.en)
                return
            token = secrets.token_hex(8)
            self.tokens[token] = pid
            conn.pid, conn.name, conn.cid = pid, name, data.get("cid")
            self.by_pid[pid] = conn
            if self.host_pid is None:
                self.host_pid = pid
            self.log.info(f"JOIN   {conn.who} is player #{pid}"
                          f"{' (host)' if pid == self.host_pid else ''}; players: {len(g.players)}")
            conn.send("WELCOME", self._welcome(pid, token), ref=seq)
            self._publish([{"kind": "join", "bn": f"{name} রুমে যোগ দিয়েছেন", "en": f"{name} joined the room"}])

    def _join_spectator(self, conn: ClientConn, name: str, cid, seq):
        """A spectator gets no seat and no token; allowed in the lobby AND mid-game."""
        conn.spectator, conn.name, conn.cid = True, name or "Spectator", cid
        self.spectators.add(conn)
        self.log.info(f"SPECTATE {conn.who} is watching; spectators: {len(self.spectators)}")
        conn.send("WELCOME", self._welcome(None, None, spectator=True), ref=seq)
        # the publish also gives the new spectator its first STATE (with dice_commit)
        self._publish([{"kind": "spectator", "bn": f"{conn.name} দর্শক হিসেবে দেখছেন",
                        "en": f"{conn.name} is watching as a spectator"}])

    def _welcome(self, pid: int | None, token: str | None, reconnected: bool = False,
                 spectator: bool = False) -> dict:
        return {"player_id": pid, "spectator": spectator, "token": token, "reconnected": reconnected,
                "host_id": self.host_pid, "server_name": self.args.name, "heartbeat": HEARTBEAT_INTERVAL,
                "locked": bool(self.password),
                "board": {"tiles": self.data["tiles"], "groups": self.data["groups"],
                          "rules": self.game.rules, "tokens": self.data["tokens"],
                          "meta": self.data["meta"]}}

    def on_disconnect(self, conn: ClientConn, reason: str):
        with self._stats_lock:                      # keep the totals of finished connections
            for k in ("msgs_in", "msgs_out", "bytes_in", "bytes_out"):
                self.closed_totals[k] += getattr(conn, k)
            self.closed_totals["conns"] += 1
        with self.lock:
            self.conns.discard(conn)
            if conn.spectator:
                if conn in self.spectators:
                    self.spectators.discard(conn)
                    self.log.info(f"SPECTATE {conn.who} left; spectators: {len(self.spectators)}")
                    if self.running:
                        self._publish([{"kind": "spectator", "bn": f"{conn.name} দেখা শেষ করলেন",
                                        "en": f"{conn.name} stopped watching"}])
                return
            pid = conn.pid
            if pid is None or self.by_pid.get(pid) is not conn:
                return
            del self.by_pid[pid]
            g = self.game
            if g.state == "lobby":
                g.remove_player(pid)
                self.dedupe.pop(pid, None)
                for t, p in list(self.tokens.items()):
                    if p == pid:
                        del self.tokens[t]
                if self.host_pid == pid:
                    self.host_pid = g.order[0] if g.order else None
                self.log.info(f"LEAVE  {conn.name} left the lobby; players: {len(g.players)}")
                self._publish([{"kind": "leave", "bn": f"{conn.name} চলে গেছেন", "en": f"{conn.name} left"}])
            elif g.state == "playing" and not g.players[pid].bankrupt:
                g.set_connected(pid, False)
                self.disconnected_at[pid] = time.monotonic()
                self.log.warning(f"HOLD   seat of {conn.name} for {RECONNECT_GRACE:.0f}s (waiting for reconnect)")
                # the publish restarts the turn timer with DISCONNECTED_TURN_WAIT if it is their turn
                self._publish([{"kind": "disconnect",
                                "bn": f"{conn.name}-এর সংযোগ বিচ্ছিন্ন — {int(RECONNECT_GRACE)} সেকেন্ড অপেক্ষা",
                                "en": f"{conn.name} disconnected - seat held for {int(RECONNECT_GRACE)}s"}])

    # ----------------------------------------------------------------- timers
    def _update_timers(self, snap: dict, actor: int | None = None):
        """Set the turn and auction deadlines after a state change (caller holds the lock).

        * During an auction the turn timer is PAUSED and the auction timer runs.
        * The turn timer restarts when the turn moves on, when the current player
          (dis)connects, or when the current player acts. Actions of OTHER players
          (a bid, accepting a trade, a reconnect) do not give the current player more time.
        """
        now = time.monotonic()
        g = self.game
        if snap.get("state") != "playing":
            self.turn_deadline = self.auction_deadline = None
            self._auction_tile = self._turn_key = None
            return
        auction = snap.get("auction")
        if auction or snap.get("phase") == "auction":
            tile = auction.get("tile") if isinstance(auction, dict) else None
            if self.auction_deadline is None or tile != self._auction_tile:
                self.auction_deadline = now + self.auction_seconds
                self._auction_tile = tile
                self.log.info(f"AUCTION timer started for tile {tile}: {self.auction_seconds:g}s "
                              f"(+{self.auction_extend:g}s after each bid); turn timer paused")
            self.turn_deadline = None
            self._turn_key = None                  # so the turn timer restarts after the auction
            return
        self.auction_deadline = self._auction_tile = None
        cur = snap.get("current")
        connected = bool(cur in g.players and g.players[cur].connected)
        key = (cur, connected)
        if key != self._turn_key or actor == cur or self.turn_deadline is None:
            wait = self.args.turn_timeout if connected else DISCONNECTED_TURN_WAIT
            self.turn_deadline = now + wait if wait else None
            self._turn_key = key

    # ----------------------------------------------------------------- broadcasting
    def _state(self, snap: dict | None = None) -> dict:
        s = snap if snap is not None else self.game.snapshot()
        now = time.monotonic()
        s["host_id"] = self.host_pid
        s["max_rounds"] = self.game.max_rounds
        s["version"] = self.version
        s["turn_seconds_left"] = (max(0, math.ceil(self.turn_deadline - now))
                                  if self.turn_deadline and s["state"] == "playing" else None)
        in_auction = bool(s.get("auction")) or s.get("phase") == "auction"
        s["auction_seconds_left"] = (max(0, math.ceil(self.auction_deadline - now))
                                     if self.auction_deadline and in_auction else None)
        s["dice_commit"] = self.fair.commit          # commitment to the NEXT seed
        s["spectators"] = len(self.spectators)
        s["locked"] = bool(self.password)
        return _detached(s)

    def _broadcast(self, mtype: str, data: dict):
        for c in list(self.by_pid.values()) + list(self.spectators):
            c.send(mtype, data)

    def _log_event(self, e: dict):
        if e.get("kind") == "dice_proof":
            self.log.info(f"FAIRDICE reveal seed={e['seed']} commit={e['commit']} "
                          f"nonce={e['nonce'] or '-'} rolls={e['rolls']}")
        else:
            self.log.info(f"GAME   {e.get('en', e.get('kind'))}")

    def _publish(self, events: list[dict], actor: int | None = None):
        """Send events + the new full state to everybody (caller holds self.lock).

        Order seen by every client: the requester's OK/ERROR (already queued),
        then EVENT, then STATE - spectators included.
        """
        g = self.game
        self.version += 1
        self.dirty = True
        for e in events:
            self._log_event(e)
        snap = g.snapshot()
        self._update_timers(snap, actor)
        state = self._state(snap)
        if events:
            self._broadcast("EVENT", {"events": _detached(events)})
        self._broadcast("STATE", state)
        if g.state == "over":
            self._broadcast("GAME_OVER", {"winner": g.winner,
                                          "name": g.players[g.winner].name if g.winner else None})

    # ----------------------------------------------------------------- statistics (F13)
    def stats_snapshot(self) -> dict:
        conns = list(self.conns)
        with self._stats_lock:
            tot = dict(self.closed_totals)
        for c in conns:
            for k in ("msgs_in", "msgs_out", "bytes_in", "bytes_out"):
                tot[k] += getattr(c, k)
        rtts = [c.rtt_ms for c in conns if c.rtt_ms is not None]
        tot.update(open=len(conns), players=sum(1 for c in conns if c.pid is not None),
                   player_ips=len({c.addr[0] for c in conns if c.pid is not None}),
                   spectators=sum(1 for c in conns if c.spectator),
                   avg_rtt_ms=(sum(rtts) / len(rtts)) if rtts else None,
                   uptime_s=int(time.monotonic() - self.started), saves=self.saves_written)
        return tot

    def log_stats(self, final: bool = False):
        s = self.stats_snapshot()
        rtt = f"{s['avg_rtt_ms']:.1f}ms" if s["avg_rtt_ms"] is not None else "-"
        self.log.info(f"STATS  {'(final) ' if final else ''}conns={s['open']} players={s['players']} "
                      f"spectators={s['spectators']} player_ips={s['player_ips']} msgs in/out={s['msgs_in']}/{s['msgs_out']} "
                      f"bytes in/out={s['bytes_in']}/{s['bytes_out']} avg_rtt={rtt} "
                      f"closed_conns={s['conns']} saves={s['saves']} uptime={s['uptime_s']}s")
        for c in list(self.conns):
            crtt = f"{c.rtt_ms:.1f}ms" if c.rtt_ms is not None else "-"
            self.log.debug(f"STATS  {c.who}: in {c.msgs_in} msgs/{c.bytes_in} B, "
                           f"out {c.msgs_out} msgs/{c.bytes_out} B, rtt {crtt}")

    # ----------------------------------------------------------------- save / load (F11)
    def _save_payload(self) -> dict:
        """Everything needed to resume (caller holds self.lock)."""
        return {"format": SAVE_FORMAT, "format_version": SAVE_FORMAT_VERSION,
                "saved_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                "protocol": PROTOCOL_VERSION, "server_name": self.args.name,
                "host_pid": self.host_pid, "tokens": dict(self.tokens),
                "version": self.version,
                # remembered replies: a client that retransmits after the restart is not executed twice
                "dedupe": {str(pid): {"cid": d["cid"], "seq": d["seq"],
                                      "replies": [[s, r] for s, r in d["replies"].items()]}
                           for pid, d in self.dedupe.items()},
                "game": self.game.to_dict()}

    def save_now(self, reason: str = "autosave", force: bool = False) -> bool:
        """Copy the state under the lock, then write it atomically WITHOUT the lock."""
        if not self.save_path:
            return False
        with self._save_io_lock:
            with self.lock:
                if not (self.dirty or force):
                    return False
                # json.dumps is the copy: a string cannot change after we release the lock
                text = json.dumps(self._save_payload(), ensure_ascii=False)
                version, self.dirty = self.version, False
            tmp = self.save_path.with_name(self.save_path.name + ".tmp")
            try:
                self.save_path.parent.mkdir(parents=True, exist_ok=True)
                with open(tmp, "w", encoding="utf-8") as f:
                    f.write(text)
                    f.flush()
                    os.fsync(f.fileno())      # really on disk before we swap it in
                self._replace(tmp, self.save_path)
            except OSError as e:
                self.dirty = True                   # try again at the next tick
                self.log.warning(f"SAVE   failed ({reason}): {e}")
                return False
            self._last_save = time.monotonic()
            self.saves_written += 1
            level = 20 if (reason != "autosave" or self.saves_written == 1) else 10
            self.log.log(level, f"SAVE   {reason}: version {version} written to {self.save_path} "
                                f"({len(text)} B)")
            return True

    @staticmethod
    def _replace(tmp: Path, dest: Path):
        # os.replace is atomic: a reader (or a crash) sees the old file or the new one,
        # never half a file. On Windows it fails while another program has the file
        # open (antivirus, an editor), so try a few times.
        for attempt in range(5):
            try:
                os.replace(tmp, dest)
                return
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.05)

    def _load(self, path: Path):
        """Resume a saved game. Every player starts disconnected with a held seat."""
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self.log.warning(f"LOAD   {path} does not exist - starting a new game")
            return
        except (OSError, ValueError) as e:
            self.log.error(f"LOAD   cannot read {path}: {e}")
            raise SystemExit(f"cannot load {path}: {e}")
        if not isinstance(saved, dict) or saved.get("format") != SAVE_FORMAT \
                or saved.get("format_version") != SAVE_FORMAT_VERSION:
            self.log.error(f"LOAD   {path} is not a {SAVE_FORMAT} v{SAVE_FORMAT_VERSION} file")
            raise SystemExit(f"{path} is not a save file of this game")
        game = saved.get("game") or {}
        if game.get("state") == "lobby":
            self.log.warning("LOAD   the saved game never started (lobby) - starting a new room")
            return
        try:
            self.game = Game.from_dict(self.data, game, dice=self.fair.roll)
        except (KeyError, TypeError, ValueError) as e:
            self.log.error(f"LOAD   {path} has a damaged game section: {e!r}")
            raise SystemExit(f"cannot load {path}: damaged game data ({e!r})")
        g = self.game
        self._apply_rule_overrides()
        if self.args.max_rounds:                         # an explicit --max-rounds wins over the save
            g.max_rounds = self.args.max_rounds
        self.tokens = {t: p for t, p in (saved.get("tokens") or {}).items()
                       if isinstance(t, str) and p in g.players}
        hp = saved.get("host_pid")
        self.host_pid = hp if hp in g.players else (g.order[0] if g.order else None)
        for pid_s, d in (saved.get("dedupe") or {}).items():
            try:
                replies = OrderedDict((int(s), r) for s, r in d["replies"])
                self.dedupe[int(pid_s)] = {"cid": d["cid"], "seq": int(d["seq"]), "replies": replies}
            except (KeyError, TypeError, ValueError):
                continue
        # Jump the version far ahead: the save can be up to ~2 s older than what the
        # clients saw last, and a version number must never mean two different states.
        self.version = int(saved.get("version") or 0) + 1000
        now = time.monotonic()
        for pid, p in g.players.items():
            g.set_connected(pid, False)
            if g.state == "playing" and not p.bankrupt:
                self.disconnected_at[pid] = now           # seat held for RECONNECT_GRACE
        self._update_timers(g.snapshot())               # current player: DISCONNECTED_TURN_WAIT
        self.log.info(f"LOAD   resumed '{saved.get('server_name')}' saved at {saved.get('saved_at')}: "
                      f"state {g.state}, round {g.round}/{g.max_rounds or '-'}, {len(g.players)} players, "
                      f"{len(self.tokens)} session tokens; waiting {RECONNECT_GRACE:.0f}s for reconnects")


def main():
    setup_console_utf8()          # before argparse: --help prints Bangla even when redirected
    ap = argparse.ArgumentParser(description="ধনী হবার মজার খেলা - game server")
    ap.add_argument("--host", default="0.0.0.0", help="IP to bind (0.0.0.0 = all network interfaces)")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT, help="TCP port (default 5050)")
    ap.add_argument("--name", default="Dhoni Room", help="room name shown in LAN discovery")
    ap.add_argument("--cash", type=int, default=None, help="starting money per player")
    ap.add_argument("--max-rounds", type=int, default=0, help="end after N rounds (0 = no limit)")
    ap.add_argument("--turn-timeout", type=int, default=120, help="seconds of inactivity before a turn is auto-played (0 = off)")
    ap.add_argument("--max-conns", type=int, default=12, help="max simultaneous TCP connections")
    ap.add_argument("--no-discovery", action="store_true", help="disable the UDP discovery responder")
    ap.add_argument("--discovery-port", type=int, default=DISCOVERY_PORT, help="UDP discovery port (default 5051)")
    ap.add_argument("--password", default=None, help="room password (players and spectators must send it)")
    ap.add_argument("--save", default=None, metavar="FILE",
                    help="autosave the game to FILE (a bare name goes into saves/)")
    ap.add_argument("--load", default=None, metavar="FILE",
                    help="resume the game saved in FILE (and keep autosaving to it unless --save is given)")
    ap.add_argument("--auction-seconds", type=int, default=None, help="auction length (overrides the rules)")
    ap.add_argument("--stats-interval", type=float, default=STATS_INTERVAL,
                    help="seconds between STATS log lines (0 = off)")
    ap.add_argument("-v", "--verbose", action="store_true", help="also log PING/PONG heartbeats")
    args = ap.parse_args()
    if not (1 <= args.port <= 65535 and 1 <= args.discovery_port <= 65535):
        ap.error("TCP and discovery ports must be in 1..65535")
    if args.turn_timeout < 0 or args.max_rounds < 0 or args.max_conns < 2:
        ap.error("Use non-negative timeouts and rounds, and at least 2 connections")
    if (args.auction_seconds is not None and args.auction_seconds < 1) or (args.cash or 0) < 0:
        ap.error("Auction duration must be positive and cash cannot be negative")
    log = make_logger("SERVER", verbose=args.verbose)
    Server(args, log).serve_forever()


if __name__ == "__main__":
    main()
