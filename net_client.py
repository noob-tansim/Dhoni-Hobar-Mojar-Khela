"""
net_client.py - the client side of the network protocol (used by BOTH the
console client and the Tkinter GUI client).

Responsibilities
  * connect to host:port, send HELLO (+ room password / spectate flag),
    receive WELCOME (+ save the session token; spectators get none)
  * reader thread: receive frames, answer PING with PONG, match OK/ERROR to
    the request they acknowledge (by "ref"), pass everything else to the UI
  * fair dice: every ROLL carries a random nonce, and every dice_proof event is
    verified against the commit announced in the previous STATE BEFORE the UI
    sees it (event["verified"] = True/False)
  * watchdog thread: if the server is silent for HEARTBEAT_TIMEOUT -> treat the
    connection as dead; warn when a request is not ACKed within ACK_TIMEOUT
  * automatic reconnect with exponential back-off (1, 2, 4, 8, 8 ... s) using the
    saved token, then re-send every command that was never acknowledged
    (the server drops duplicates by sequence number)
  * traffic statistics (self.stats) for the GUI network panel / console "net"

The UI gives two callbacks:
  on_message(msg)          every server message except PING/PONG
  on_status(text, level)   connection status changes ("connected", "reconnecting"...)
Callbacks run on the network thread; a GUI must hand them over to its own thread.
"""
from __future__ import annotations

import hashlib
import json
import secrets
import socket
import threading
import time
import uuid
from collections import deque
from pathlib import Path

import fairdice
from common import (ACK_TIMEOUT, APP_DIR, DISCOVERY_MAGIC, DISCOVERY_PORT, HEARTBEAT_INTERVAL,
                    HEARTBEAT_TIMEOUT, PROTOCOL_VERSION, QUIET_TYPES, ProtocolError, describe,
                    encode_frame, get_lan_ips, make_msg, recv_frame)

SESSION_DIR = APP_DIR / "sessions"            # writable even when running as a frozen .exe
NO_ACK_TYPES = {"PING", "PONG", "BYE"}
# errors after which reconnecting cannot help
FATAL_ERRORS = {"GAME_STARTED", "BAD_VERSION", "ROOM_FULL", "SERVER_FULL", "BAD_NAME", "BAD_PASSWORD"}


class NetworkClient:
    def __init__(self, host: str, port: int, name: str, log, on_message, on_status=None,
                 max_retries: int = 12, password: str | None = None, spectate: bool = False):
        self.host, self.port, self.name, self.log = host, port, name, log
        self.on_message = on_message
        self.on_status = on_status or (lambda text, level="info": None)
        self.max_retries = max_retries          # 12 tries = about 80 s: survives a server restart
        self.password = password
        self.spectate = bool(spectate)
        self.cid = uuid.uuid4().hex[:12]        # identifies this client process
        self.sock: socket.socket | None = None
        self.player_id: int | None = None
        self.spectator = False                  # set from WELCOME
        self.token: str | None = None if self.spectate else self._load_token()
        self.seq = 0
        self.pending: dict[int, dict] = {}       # seq -> {"msg", "sent", "warned"}
        self.connected = False
        self.closing = False
        self._gen = 0                            # increases with every new TCP connection
        self.last_rx = time.monotonic()
        self._last_ping = 0.0
        self.rtt_ms: float | None = None
        self.stats = {"msgs_sent": 0, "msgs_recv": 0, "bytes_sent": 0, "bytes_recv": 0,
                      "reconnects": 0, "acks_late": 0, "rtt_ms": None}
        self.fair = {"commit": None, "verified": 0, "failed": 0, "last_ok": None}
        self._my_nonces: deque = deque(maxlen=16)   # nonces of our own ROLLs (shown in the log)
        self._send_lock = threading.Lock()
        self._state_lock = threading.Lock()

    # ---------------------------------------------------------------- session token
    def _token_file(self) -> Path:
        safe = "".join(ch for ch in f"{self.host}_{self.port}_{self.name}" if ch.isalnum() or ch in "._-")
        key = f"{self.host}_{self.port}_{self.name}"
        if key != safe or len(safe) > 100:
            # Bangla vowel signs are combining marks. Dropping them can merge seats.
            suffix = hashlib.sha256(key.encode("utf-8")).hexdigest()[:20]
            safe = f"{safe[:70]}_{suffix}"
        return SESSION_DIR / f"{safe}.json"

    def _load_token(self):
        try:
            return json.loads(self._token_file().read_text(encoding="utf-8")).get("token")
        except (OSError, ValueError, AttributeError):
            return None

    def _save_token(self, token: str):
        try:
            SESSION_DIR.mkdir(parents=True, exist_ok=True)
            self._token_file().write_text(json.dumps({"token": token}), encoding="utf-8")
        except OSError as e:
            self.log.warning(f"TOKEN   could not save the session token: {e}")

    def forget_token(self):
        self.token = None
        try:
            self._token_file().unlink()
        except OSError:
            pass

    # ---------------------------------------------------------------- connect
    def connect(self) -> bool:
        """Open the TCP connection and say HELLO. Returns False if it fails."""
        try:
            self.log.info(f"CONNECT -> {self.host}:{self.port} ...")
            sock = socket.create_connection((self.host, self.port), timeout=5)
            sock.settimeout(None)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except (OSError, ValueError, OverflowError) as e:
            self.log.error(f"CONNECT failed: {e}")
            return False
        if self.closing:
            sock.close()
            return False
        local = sock.getsockname()
        self.log.info(f"CONNECTED {local[0]}:{local[1]} -> {self.host}:{self.port}")
        self._gen += 1
        self.sock, self.connected, self.last_rx = sock, True, time.monotonic()
        threading.Thread(target=self._reader, args=(sock, self._gen), name="net-rx", daemon=True).start()
        if not getattr(self, "_watchdog_started", False):
            self._watchdog_started = True
            threading.Thread(target=self._watchdog, name="net-watchdog", daemon=True).start()
        hello = {"name": self.name, "version": PROTOCOL_VERSION, "token": self.token,
                 "cid": self.cid, "spectate": self.spectate}
        if self.password is not None:
            hello["password"] = self.password
        self.send("HELLO", hello)
        return True

    def close(self):
        """User quits: say BYE and close."""
        self.closing = True
        if self.connected:
            self.send("BYE")
            time.sleep(0.2)
        self._drop_socket()
        st, fair = self.stats, self.fair
        self.log.info(f"NETSTATS sent {st['msgs_sent']} msgs / {st['bytes_sent']} B, received "
                      f"{st['msgs_recv']} msgs / {st['bytes_recv']} B, reconnects {st['reconnects']}, "
                      f"late ACKs {st['acks_late']}, last RTT {st['rtt_ms']} ms, "
                      f"fair dice verified {fair['verified']} / failed {fair['failed']}")

    def _drop_socket(self):
        sock, self.sock, self.connected = self.sock, None, False
        if sock:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            sock.close()

    # ---------------------------------------------------------------- send
    def send(self, mtype: str, data: dict | None = None, _resend: dict | None = None) -> int | None:
        if mtype == "ROLL" and _resend is None:
            # Fair dice: our random nonce is mixed into the server's committed seed,
            # so the server could not have chosen a seed that is good for this roll.
            data = dict(data or {})
            if "nonce" not in data:
                data["nonce"] = secrets.token_hex(8)
            self._my_nonces.append(data["nonce"])
        with self._state_lock:
            if _resend is None:
                self.seq += 1
                msg = make_msg(mtype, self.seq, data)
            else:
                msg = _resend
            if mtype not in NO_ACK_TYPES:
                self.pending[msg["seq"]] = {"msg": msg, "sent": time.monotonic(), "warned": False}
        sock = self.sock
        if not self.connected or sock is None:
            self.log.warning(f"QUEUED  {describe(msg)} (offline - will send after reconnect)")
            return msg["seq"]
        raw = encode_frame(msg)
        try:
            with self._send_lock:
                sock.sendall(raw)
                self.stats["msgs_sent"] += 1
                self.stats["bytes_sent"] += len(raw)
        except OSError as e:
            self.log.error(f"SEND failed for {describe(msg)}: {e}")
            self._drop_socket()
            return msg["seq"]
        level = 10 if mtype in QUIET_TYPES else 20
        self.log.log(level, f"SEND -> server  {'(retransmit) ' if _resend else ''}{describe(msg, len(raw))}")
        return msg["seq"]

    # ---------------------------------------------------------------- receive
    def _reader(self, sock: socket.socket, gen: int):
        reason = "server closed the connection"
        try:
            while True:
                msg, nbytes = recv_frame(sock)
                self.last_rx = time.monotonic()
                self.stats["msgs_recv"] += 1
                self.stats["bytes_recv"] += nbytes
                mtype = msg["type"]
                level = 10 if mtype in QUIET_TYPES else 20
                self.log.log(level, f"RECV <- server  {describe(msg, nbytes)}")
                if mtype == "PING":
                    self.send("PONG", {"t": msg["data"].get("t")})
                    continue
                if mtype == "PONG":                  # answer to OUR ping: pure network RTT
                    t = msg["data"].get("t")
                    if type(t) in (int, float) and 0 < t < 1e12:
                        self.rtt_ms = (time.time() - t) * 1000
                        self.stats["rtt_ms"] = round(self.rtt_ms, 1)
                    continue
                ref = msg.get("ref")
                if ref is not None:
                    with self._state_lock:
                        req = self.pending.pop(ref, None)
                    if req:
                        self.rtt_ms = (time.monotonic() - req["sent"]) * 1000
                        self.stats["rtt_ms"] = round(self.rtt_ms, 1)
                        self.log.debug(f"ACK     #{ref} {req['msg']['type']} answered in {self.rtt_ms:.1f} ms")
                if mtype == "KICK" and msg["data"].get("replaced"):
                    self.closing = True  # do not steal the seat back in a reconnect loop
                if mtype == "WELCOME":
                    self._on_welcome(msg)
                elif mtype == "EVENT":
                    self._check_fair_dice(msg["data"].get("events"))     # BEFORE the UI sees it
                elif mtype == "STATE":
                    commit = msg["data"].get("dice_commit")
                    if isinstance(commit, str):
                        self.fair["commit"] = commit                     # for the NEXT dice_proof
                if mtype == "ERROR" and msg["data"].get("code") in FATAL_ERRORS:
                    self.log.error(f"Server refused us: {msg['data'].get('code')} "
                                   f"({msg['data'].get('en')}) - not reconnecting")
                    self.closing = True
                    if msg["data"].get("code") == "GAME_STARTED":
                        self.forget_token()         # the old session no longer exists
                try:
                    self.on_message(msg)
                except Exception:
                    self.log.exception("UI callback failed")
        except ProtocolError as e:
            reason = f"protocol error: {e}"
        except (ConnectionError, OSError) as e:
            reason = f"connection lost: {e}"
        if self.closing:
            if gen == self._gen:
                self._drop_socket()
            self.log.info("CLOSED  connection closed")
            self.on_status("closed", "info")
            return
        if gen == self._gen:                       # ignore readers of older, replaced connections
            self.log.warning(f"DISCONNECTED: {reason}")
            self._drop_socket()
            threading.Thread(target=self._reconnect_loop, name="net-reconnect", daemon=True).start()

    def _on_welcome(self, msg: dict):
        d = msg["data"]
        self.on_status("connected", "info")
        self.player_id = d.get("player_id")
        self.spectator = bool(d.get("spectator"))
        if self.spectator:
            self.token = None                   # spectators have no seat to resume
            self.log.info("JOINED as a spectator (watching only)")
        else:
            self.token = d.get("token")
            if self.token:
                self._save_token(self.token)
            self.log.info(f"JOINED as player #{self.player_id}"
                          f"{' (session resumed)' if d.get('reconnected') else ''}"
                          f"{' [password-protected room]' if d.get('locked') else ''}")
        # resend everything the server never acknowledged (except the HELLO just answered)
        with self._state_lock:
            todo = [p["msg"] for s, p in sorted(self.pending.items()) if p["msg"]["type"] != "HELLO"]
            for s in [s for s, p in self.pending.items() if p["msg"]["type"] == "HELLO"]:
                del self.pending[s]
        for m in todo:
            self.log.warning(f"RETRANSMIT #{m['seq']} {m['type']} (no ACK before the connection dropped)")
            self.send(m["type"], _resend=m)

    # ---------------------------------------------------------------- fair dice (F10)
    def _check_fair_dice(self, events):
        """Mark every dice_proof event verified=True/False before the UI sees it.

        A proof is good when sha256(seed) equals the commit from the PREVIOUS
        STATE (announced before we could know the dice), when every roll can be
        recomputed from (seed, nonce, i), and when the "dice" events of the same
        batch show exactly those rolls.
        """
        if not isinstance(events, list):
            return
        dice_seen: list = []
        expected = self.fair["commit"]
        for e in events:
            if not isinstance(e, dict):
                continue
            if e.get("kind") == "dice":
                dice_seen.append(e.get("dice"))
            elif e.get("kind") == "dice_proof":
                problem = self._proof_problem(e, expected, dice_seen)
                ok = problem is None
                e["verified"] = ok
                self.fair["last_ok"] = ok
                self.fair["verified" if ok else "failed"] += 1
                mine = " (with my nonce)" if e.get("nonce") and e.get("nonce") in self._my_nonces else ""
                if ok:
                    self.log.info(f"FAIRDICE verified{mine}: sha256(seed) = commit {str(e.get('commit'))[:16]}..., "
                                  f"rolls {e.get('rolls')} recomputed")
                else:
                    self.log.warning(f"FAIRDICE FAILED{mine}: {problem} (commit {str(e.get('commit'))[:16]}..., "
                                     f"rolls {e.get('rolls')})")
                dice_seen, expected = [], None   # a 2nd proof in one batch has no announced commit

    @staticmethod
    def _proof_problem(proof: dict, expected: str | None, dice_seen: list) -> str | None:
        if not fairdice.verify(proof):
            return "the seed does not match its commit or the rolls"
        if not fairdice.verify(proof, expected_commit=expected):
            return "the commit differs from the one announced before the roll"
        if dice_seen != [list(r) for r in proof["rolls"]]:
            return "the dice shown differ from the proof"
        return None

    # ---------------------------------------------------------------- reliability
    def _watchdog(self):
        while not self.closing:
            time.sleep(1.0)
            now = time.monotonic()
            if self.connected and now - self.last_rx > HEARTBEAT_TIMEOUT:
                self.log.warning(f"HEARTBEAT: nothing from server for {now - self.last_rx:.0f}s - "
                                 "assuming the connection is dead")
                self._drop_socket()                 # reader thread wakes up and reconnects
            elif self.connected and now - self._last_ping >= HEARTBEAT_INTERVAL:
                self._last_ping = now               # our own PING measures the round-trip time,
                self.send("PING", {"t": time.time()})   # even for a spectator who never sends commands
            with self._state_lock:
                late = [p for p in self.pending.values()
                        if not p["warned"] and now - p["sent"] > ACK_TIMEOUT]
                for p in late:
                    p["warned"] = True
            for p in late:
                self.stats["acks_late"] += 1
                self.log.warning(f"NO ACK for #{p['msg']['seq']} {p['msg']['type']} after {ACK_TIMEOUT:.0f}s")
                self.on_status(f"server not answering ({p['msg']['type']})", "warning")

    def _reconnect_loop(self):
        delay = 1.0
        for attempt in range(1, self.max_retries + 1):
            if self.closing:
                return
            self.on_status(f"reconnecting (attempt {attempt}/{self.max_retries})", "warning")
            self.log.warning(f"RECONNECT attempt {attempt}/{self.max_retries} in {delay:.0f}s")
            time.sleep(delay)
            if self.closing:
                return
            with self._state_lock:      # old HELLOs are obsolete; a fresh one is sent
                for s in [s for s, p in self.pending.items() if p["msg"]["type"] == "HELLO"]:
                    del self.pending[s]
            if self.connect():
                self.stats["reconnects"] += 1
                self.log.info(f"RECONNECT succeeded on attempt {attempt} "
                              f"(reconnects so far: {self.stats['reconnects']})")
                return
            delay = min(delay * 2, 8.0)
        self.log.error("RECONNECT gave up - restart the client to try again")
        self.on_status("disconnected", "error")


def discover_servers(log=None, timeout: float = 2.0, port: int = DISCOVERY_PORT) -> list[dict]:
    """Broadcast a UDP 'who is there?' on the LAN and collect answers.

    Each answer: {name, port, version, state, players, max, locked, ip}.
    """
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    s.settimeout(0.3)
    lan_ips = get_lan_ips()
    # 127.0.0.1 also finds a server on this same laptop when there is no network at all
    targets = {"255.255.255.255", "127.0.0.1"}
    for ip in lan_ips:                           # also x.y.z.255 (helps with several adapters)
        targets.add(".".join(ip.split(".")[:3] + ["255"]))
    for t in sorted(targets):
        try:
            s.sendto(DISCOVERY_MAGIC, (t, port))
            if log:
                log.info(f"UDP     discovery broadcast -> {t}:{port}")
        except OSError:
            pass
    found, end = {}, time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            data, addr = s.recvfrom(1024)
        except socket.timeout:
            continue
        except OSError:
            break
        try:
            info = json.loads(data.decode("utf-8"))
            if (not isinstance(info, dict) or info.get("version") != PROTOCOL_VERSION
                    or not isinstance(info.get("name"), str) or type(info.get("port")) is not int
                    or not (1 <= info["port"] <= 65535)
                    or type(info.get("players")) is not int or type(info.get("max")) is not int
                    or not (0 <= info["players"] <= info["max"])
                    or not info["name"].isprintable()
                    or info.get("state") not in ("playing", "over", "lobby")):
                continue
            info["ip"] = addr[0]
            if (addr[0], info.get("port")) not in found and log:
                log.info(f"UDP     found server '{info.get('name')}' at {addr[0]}:{info.get('port')}"
                         f"{' (password)' if info.get('locked') else ''}")
            found[(addr[0], info.get("port"))] = info
        except (ValueError, RecursionError):
            pass
    s.close()
    # the same local server answers on 127.0.0.1 AND on our LAN IP: keep the LAN entry
    lan = {(i.get("port"), i.get("name")) for i in found.values() if i["ip"] in lan_ips}
    rooms = [i for i in found.values()
             if not (i["ip"].startswith("127.") and (i.get("port"), i.get("name")) in lan)]
    if log:
        log.info(f"UDP     discovery finished | {len(rooms)} room(s)")
    return rooms
