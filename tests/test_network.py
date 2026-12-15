"""
Protocol / reliability tests against a REAL server running in a background thread.
Each test talks raw TCP, exactly like a client would.

    python -m unittest discover -s tests -v

Ports: ephemeral ports chosen by the OS (never 5050/5051).
"""
import argparse
import json
import logging
import os
import queue
import shutil
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import fairdice  # noqa: E402
import net_client  # noqa: E402
import server as server_module  # noqa: E402
from common import PROTOCOL_VERSION, encode_frame, make_msg, recv_frame  # noqa: E402
from engine import Game  # noqa: E402
from server import Server  # noqa: E402


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def free_udp_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class LogCapture(logging.Handler):
    """Keeps every log line so tests can check that a behaviour was logged."""

    def __init__(self):
        super().__init__(logging.DEBUG)
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())

    def has(self, text) -> bool:
        return any(text in line for line in list(self.lines))


def test_logger(name: str):
    log = logging.getLogger(f"test.{name}")
    log.handlers.clear()
    log.setLevel(logging.DEBUG)
    cap = LogCapture()
    log.addHandler(cap)
    log.propagate = False
    return log, cap


def server_args(port, **over):
    args = dict(host="127.0.0.1", port=port, name="T", cash=1500, max_rounds=0, turn_timeout=0,
                max_conns=12, no_discovery=True, verbose=False, discovery_port=None, password=None,
                save=None, load=None, auction_seconds=None, stats_interval=0)
    args.update(over)
    return argparse.Namespace(**args)


class Raw:
    """Minimal raw-socket client used by the tests."""

    def __init__(self, port):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=3)
        self.seq = 0

    def send(self, mtype, data=None, seq=None):
        if seq is None:
            self.seq += 1
            seq = self.seq
        self.sock.sendall(encode_frame(make_msg(mtype, seq, data)))
        return seq

    def expect(self, *types, timeout=3.0):
        """Read frames until one of `types` arrives (others are skipped)."""
        end = time.time() + timeout
        while time.time() < end:
            msg, _ = recv_frame(self.sock)
            if msg["type"] in types:
                return msg
        raise AssertionError(f"did not receive {types}")

    def hello(self, name, token=None, cid="test"):
        self.send("HELLO", {"name": name, "version": PROTOCOL_VERSION, "token": token, "cid": cid + name})
        return self.expect("WELCOME", "ERROR")

    def close(self):
        self.sock.close()


class Peer:
    """Raw client with a background reader thread: messages are queued, PINGs answered,
    so a test can wait for exactly the message it needs (by type, ref or content)."""

    def __init__(self, port):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=5)
        self.sock.settimeout(None)
        self.q: queue.Queue = queue.Queue()
        self.seq = 0
        self.state = None
        self.closed = threading.Event()
        self._lock = threading.Lock()
        threading.Thread(target=self._rx, daemon=True).start()

    def _rx(self):
        try:
            while True:
                msg, _ = recv_frame(self.sock)
                if msg["type"] == "PING":
                    self.send("PONG", {"t": msg["data"].get("t")})
                    continue
                if msg["type"] == "STATE":
                    self.state = msg["data"]
                self.q.put(msg)
        except (OSError, ConnectionError, ValueError):
            pass
        finally:
            self.closed.set()

    def send(self, mtype, data=None, seq=None):
        with self._lock:
            if seq is None:
                self.seq += 1
                seq = self.seq
            self.sock.sendall(encode_frame(make_msg(mtype, seq, data)))
        return seq

    def expect(self, *types, timeout=5.0, where=None):
        end = time.time() + timeout
        while True:
            left = end - time.time()
            try:
                msg = self.q.get(timeout=max(0.01, left))
            except queue.Empty:
                raise AssertionError(f"did not receive {types}") from None
            if msg["type"] in types and (where is None or where(msg)):
                return msg
            if left <= 0:
                raise AssertionError(f"did not receive {types}")

    def request(self, mtype, data=None, seq=None, timeout=5.0):
        seq = self.send(mtype, data, seq=seq)
        return self.expect("OK", "ERROR", timeout=timeout, where=lambda m: m.get("ref") == seq)

    def event(self, kind, timeout=5.0):
        """Wait for an EVENT batch that contains an event of this kind; return that event."""
        msg = self.expect("EVENT", timeout=timeout,
                          where=lambda m: any(e.get("kind") == kind for e in m["data"]["events"]))
        return next(e for e in msg["data"]["events"] if e.get("kind") == kind)

    def hello(self, name, token=None, password=None, spectate=None, cid="test"):
        data = {"name": name, "version": PROTOCOL_VERSION, "token": token, "cid": cid + name}
        if password is not None:
            data["password"] = password
        if spectate is not None:
            data["spectate"] = spectate
        seq = self.send("HELLO", data)
        return self.expect("WELCOME", "ERROR", where=lambda m: m.get("ref") == seq)

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


ENGINE_V2 = all(hasattr(Game, m) for m in ("bid", "pass_auction", "close_auction", "propose_trade",
                                           "respond_trade", "cancel_trade", "to_dict", "from_dict"))
needs_engine_v2 = unittest.skipUnless(ENGINE_V2, "engine v2 (auction/trade/save) not available yet")


class NetworkTest(unittest.TestCase):
    def setUp(self):
        self.servers, self.clients = [], []
        self.server, self.port, self.cap = self.new_server()

    def tearDown(self):
        for c in self.clients:
            c.close()
        for srv, th in self.servers:
            srv.running = False
        for srv, th in self.servers:
            th.join(timeout=5)

    def new_server(self, **over):
        port = free_port()
        log, cap = test_logger(str(port))
        srv = Server(server_args(port, **over), log)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        self.servers.append((srv, th))
        deadline = time.time() + 3                 # wait until it accepts connections
        while time.time() < deadline:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
                break
            except OSError:
                time.sleep(0.05)
        return srv, port, cap

    def stop_server(self, srv):
        srv.running = False
        for s, th in self.servers:
            if s is srv:
                th.join(timeout=5)

    def client(self, port=None) -> Raw:
        c = Raw(port or self.port)
        self.clients.append(c)
        return c

    def peer(self, port=None) -> Peer:
        c = Peer(port or self.port)
        self.clients.append(c)
        return c

    def start_game(self):
        a, b = self.client(), self.client()
        wa, wb = a.hello("A"), b.hello("B")
        a.send("START")
        self.assertEqual(a.expect("OK", "ERROR")["type"], "OK")
        state = a.expect("STATE")
        players = {wa["data"]["player_id"]: (a, wa), wb["data"]["player_id"]: (b, wb)}
        return players, state

    def start_game_peers(self, port=None, names=("A", "B"), **hello_kw):
        """Join players with Peers, START, and return ({pid: peer}, {pid: welcome}, first playing STATE)."""
        peers, welcomes = {}, {}
        for n in names:
            p = self.peer(port)
            w = p.hello(n, **hello_kw)
            self.assertEqual(w["type"], "WELCOME", w)
            peers[w["data"]["player_id"]] = p
            welcomes[w["data"]["player_id"]] = w
        host = peers[min(peers)]
        self.assertEqual(host.request("START")["type"], "OK")
        state = host.expect("STATE", where=lambda m: m["data"]["state"] == "playing")["data"]
        return peers, welcomes, state

    def test_five_players_progress_while_another_connection_stalls_mid_frame(self):
        stalled = self.client()
        stalled.sock.sendall(encode_frame(make_msg("HELLO", 1, {"name": "Slow"}))[:2])
        peers, _, state = self.start_game_peers(names=("A", "B", "C", "D", "E"))
        self.assertEqual(self.server.stats_snapshot()["players"], 5)
        self.assertEqual(self.server.stats_snapshot()["player_ips"], 1)
        for p in peers.values():
            p.send("CHAT", {"text": "ready"})
        for p in peers.values():
            for _ in peers:
                p.expect("CHAT", timeout=3)
        self.assertEqual(peers[state["current"]].request("ROLL")["type"], "OK")
        for p in peers.values():
            p.event("dice", timeout=3)
        self.assertFalse(self.cap.has("internal error"))

    def test_delayed_actions_cannot_change_new_decisions(self):
        from common import action_data
        peers, _, state = self.start_game_peers()
        pid = state["current"]
        other = 3 - pid
        p, q = peers[pid], peers[other]
        for amount in (5, 500):
            request = {"to": other, "want_cash": amount}
            self.assertEqual(p.request("TRADE_OFFER", request)["type"], "OK")
            if amount == 5:
                stale = action_data("TRADE_ACCEPT", None, self.server.game.snapshot())
                self.assertEqual(p.request("TRADE_CANCEL")["type"], "OK")
        self.assertEqual(q.request("TRADE_ACCEPT", stale)["data"]["code"], "STALE_TRADE")
        self.assertEqual(self.server.game.trade["want_cash"], 500)
        roll = action_data("ROLL", None, state)
        self.assertEqual(p.request("ROLL", roll)["type"], "OK")
        self.assertEqual(p.request("ROLL", roll)["data"]["code"], "STALE_PLAY")
        self.assertEqual(self.server.game.roll_no, 1)

    def test_bangla_seats_keep_distinct_tokens(self):
        def seat(name):
            return net_client.NetworkClient("localhost", self.port, name, self.server.log, lambda m: None)
        self.assertNotEqual(seat("রিমা")._token_file(), seat("রমা")._token_file())

    def test_replaced_client_gets_terminal_notice(self):
        peers, welcomes, _ = self.start_game_peers()
        new = self.peer()
        reply = new.hello("A", token=welcomes[1]["data"]["token"])
        self.assertTrue(reply["data"]["reconnected"])
        self.assertTrue(peers[1].expect("KICK")["data"]["replaced"])

    def drive_to_buy(self, srv, peers):
        """Play real turns (ROLL / END_TURN) until the current player may buy a square."""
        for _ in range(80):
            with srv.lock:
                phase, cur = srv.game.phase, srv.game.current_pid()
            if phase == "buy":
                return cur
            cmd = {"roll": "ROLL", "act": "END_TURN", "debt": "BANKRUPT"}[phase]
            r = peers[cur].request(cmd)
            self.assertEqual(r["type"], "OK", r)
            time.sleep(0.06)                       # stay below the rate limit (20 msgs/s)
        self.fail("never reached the buy phase")

    # ------------------------------------------------------------------ v1 tests
    def test_handshake_ack_refers_to_request(self):
        c = self.client()
        w = c.hello("Rahim")
        self.assertEqual(w["type"], "WELCOME")
        self.assertEqual(w["ref"], 1)
        self.assertEqual(len(w["data"]["board"]["tiles"]), 40)
        self.assertFalse(w["data"]["spectator"])
        self.assertFalse(w["data"]["locked"])

    def test_command_before_hello_is_rejected(self):
        c = self.client()
        c.send("ROLL")
        self.assertEqual(c.expect("ERROR")["data"]["code"], "NOT_JOINED")

    def test_wrong_protocol_version(self):
        c = self.client()
        c.send("HELLO", {"name": "Old", "version": 1})        # a v1 client is refused cleanly
        self.assertEqual(c.expect("ERROR")["data"]["code"], "BAD_VERSION")

    def test_duplicate_name(self):
        self.client().hello("Same")
        self.assertEqual(self.client().hello("same")["data"]["code"], "BAD_NAME")

    def test_fragmented_and_glued_frames(self):
        c = self.client()
        frame = encode_frame(make_msg("HELLO", 1, {"name": "Frag", "version": PROTOCOL_VERSION}))
        for i in range(len(frame)):                       # one byte at a time
            c.sock.sendall(frame[i:i + 1])
        self.assertEqual(c.expect("WELCOME")["type"], "WELCOME")
        two = encode_frame(make_msg("CHAT", 2, {"text": "a"})) + encode_frame(make_msg("CHAT", 3, {"text": "b"}))
        c.sock.sendall(two)                               # two messages in ONE send
        self.assertEqual(c.expect("OK")["ref"], 2)
        self.assertEqual(c.expect("OK")["ref"], 3)

    def test_garbage_length_closes_connection(self):
        c = self.client()
        c.sock.sendall(struct.pack("!I", 10_000_000))     # claims a 10 MB message
        self.assertEqual(c.expect("ERROR")["data"]["code"], "PROTOCOL")
        time.sleep(0.4)
        with self.assertRaises((ConnectionError, OSError)):
            for _ in range(5):
                recv_frame(c.sock)

    def test_malformed_json(self):
        c = self.client()
        body = b"{not json"
        c.sock.sendall(struct.pack("!I", len(body)) + body)
        self.assertEqual(c.expect("ERROR")["data"]["code"], "PROTOCOL")

    def test_only_host_can_start_and_turn_order_enforced(self):
        a, b = self.client(), self.client()
        a.hello("A")
        b.hello("B")
        b.send("START")
        self.assertEqual(b.expect("ERROR")["data"]["code"], "NOT_HOST")
        a.send("START")
        state = a.expect("STATE")
        while state["data"]["state"] != "playing":
            state = a.expect("STATE")
        current = state["data"]["current"]
        other = b if current == 1 else a
        other.send("ROLL")
        self.assertEqual(other.expect("ERROR")["data"]["code"], "NOT_YOUR_TURN")

    def test_duplicate_request_is_not_executed_twice(self):
        players, state = self.start_game()
        while state["data"]["state"] != "playing":
            state = players[1][0].expect("STATE")
        cur = state["data"]["current"]
        c = players[cur][0]
        seq = c.send("ROLL")
        first = c.expect("OK", "ERROR")
        c.send("ROLL", seq=seq)                         # retransmission with the SAME seq
        second = c.expect("OK", "ERROR")
        self.assertEqual(first["type"], "OK")
        self.assertEqual(second["seq"], first["seq"])   # the stored reply is replayed
        time.sleep(0.1)
        self.assertEqual(self.server.version, state["data"]["version"] + 1)   # only ONE roll happened

    def test_reconnect_with_token_keeps_seat(self):
        players, _ = self.start_game()
        a, wa = players[1]
        token = wa["data"]["token"]
        a.close()
        time.sleep(0.3)
        self.assertFalse(self.server.game.players[1].connected)
        a2 = self.client()
        w = a2.hello("A", token=token)
        self.assertEqual(w["type"], "WELCOME")
        self.assertTrue(w["data"]["reconnected"])
        self.assertEqual(w["data"]["player_id"], 1)
        time.sleep(0.1)
        self.assertTrue(self.server.game.players[1].connected)

    def test_silent_client_is_dropped_by_heartbeat(self):
        old = server_module.HEARTBEAT_TIMEOUT, server_module.HEARTBEAT_INTERVAL
        server_module.HEARTBEAT_TIMEOUT, server_module.HEARTBEAT_INTERVAL = 2.0, 0.5
        try:
            c = self.client()
            c.hello("Silent")                   # joins, then never answers PING (like a dead Wi-Fi)
            self.assertEqual(len(self.server.game.players), 1)
            time.sleep(4.0)
            self.assertEqual(len(self.server.game.players), 0)
        finally:
            server_module.HEARTBEAT_TIMEOUT, server_module.HEARTBEAT_INTERVAL = old

    def test_welcome_sends_the_effective_rules_with_cli_overrides(self):
        srv, port, _ = self.new_server(auction_seconds=3, cash=2000)
        p = self.peer(port)
        rules = p.hello("Rules")["data"]["board"]["rules"]
        self.assertEqual(rules["auction_seconds"], 3)
        self.assertEqual(rules["starting_cash"], 2000)
        for key in ("auction_enabled", "auction_extend_seconds", "auction_min_increment",
                    "trade_enabled", "house_supply", "hotel_supply"):
            self.assertIn(key, rules)
        self.assertEqual(p.expect("STATE")["data"]["players"][0]["cash"], 2000)
        self.assertEqual(srv.auction_seconds, 3)

    # ------------------------------------------------------------------ v2: password (F8)
    def test_password_ok_and_bad(self):
        srv, port, cap = self.new_server(password="sesame")
        w = self.peer(port).hello("A", password="sesame")
        self.assertEqual(w["type"], "WELCOME")
        self.assertTrue(w["data"]["locked"])
        for pw in ("wrong", None, 12345):                 # wrong, missing, wrong type
            p = self.peer(port)
            r = p.hello("B", password=pw)
            self.assertEqual(r["type"], "ERROR")
            self.assertEqual(r["data"]["code"], "BAD_PASSWORD")
            self.assertTrue(p.closed.wait(3), "server must close after BAD_PASSWORD")
        r = self.peer(port).hello("Watcher", password="nope", spectate=True)    # spectators too
        self.assertEqual(r["data"]["code"], "BAD_PASSWORD")
        self.assertTrue(cap.has("wrong room password"))
        with srv.lock:
            self.assertEqual(len(srv.game.players), 1)

    def test_net_client_treats_bad_password_as_fatal(self):
        srv, port, _ = self.new_server(password="sesame")
        log, cap = test_logger(f"nc-pw-{port}")
        msgs = []
        c = net_client.NetworkClient("127.0.0.1", port, "PwTest", log, msgs.append,
                                     password="guess", max_retries=3)
        c.forget_token()
        try:
            self.assertTrue(c.connect())
            deadline = time.time() + 4
            while not any(m["type"] == "ERROR" for m in msgs) and time.time() < deadline:
                time.sleep(0.05)
            self.assertEqual([m["data"]["code"] for m in msgs if m["type"] == "ERROR"], ["BAD_PASSWORD"])
            time.sleep(1.5)
            self.assertTrue(c.closing)
            self.assertFalse(cap.has("RECONNECT attempt"))
        finally:
            c.closing = True
            c._drop_socket()

    # ------------------------------------------------------------------ v2: spectators (F9)
    def test_spectator_watches_chats_but_cannot_act(self):
        lobby_watcher = self.peer()
        w = lobby_watcher.hello("Early", spectate=True)              # spectators may join in the lobby
        self.assertEqual(w["type"], "WELCOME")
        peers, welcomes, state = self.start_game_peers()
        self.assertEqual(state["spectators"], 1)
        a = peers[min(peers)]

        s = self.peer()                                             # ... and mid-game
        w = s.hello("Watcher", spectate=True)
        self.assertEqual(w["type"], "WELCOME")
        self.assertIsNone(w["data"]["player_id"])
        self.assertTrue(w["data"]["spectator"])
        self.assertIsNone(w["data"]["token"])
        st = s.expect("STATE")["data"]
        self.assertEqual(st["state"], "playing")
        self.assertEqual(st["spectators"], 2)
        self.assertEqual(len(st["players"]), 2)                      # not seated

        for cmd, data in (("ROLL", None), ("START", None), ("BID", {"amount": 10}),
                          ("END_TURN", None), ("TRADE_ACCEPT", None)):
            r = s.request(cmd, data)
            self.assertEqual((r["type"], r["data"]["code"]), ("ERROR", "SPECTATOR"), cmd)

        self.assertEqual(s.request("CHAT", {"text": "hello"})["type"], "OK")
        chat = a.expect("CHAT", where=lambda m: m["data"]["text"] == "hello")["data"]
        self.assertEqual(chat["name"], "Watcher (দর্শক)")
        self.assertTrue(chat["spectator"])

        cur = state["current"]
        self.assertEqual(peers[cur].request("ROLL")["type"], "OK")
        dice = s.event("dice")                                       # spectators see every event
        self.assertEqual(len(dice["dice"]), 2)
        s.expect("STATE", where=lambda m: m["data"]["last_dice"] == dice["dice"])

        s.close()                                                    # leaving updates the count
        a.expect("STATE", where=lambda m: m["data"]["spectators"] == 1)

    def test_net_client_spectator_saves_no_token(self):
        log, _ = test_logger(f"nc-spec-{self.port}")
        msgs = []
        c = net_client.NetworkClient("127.0.0.1", self.port, "SpecTest", log, msgs.append, spectate=True)
        try:
            self.assertTrue(c.connect())
            deadline = time.time() + 4
            while not any(m["type"] == "STATE" for m in msgs) and time.time() < deadline:
                time.sleep(0.05)
            self.assertTrue(c.spectator)
            self.assertIsNone(c.player_id)
            self.assertIsNone(c.token)
            self.assertFalse(c._token_file().exists())
            self.assertIsNotNone(c.fair["commit"])
        finally:
            c.close()

    # ------------------------------------------------------------------ v2: validation (F7)
    def test_bad_request_types_are_rejected(self):
        peers, _, state = self.start_game_peers()
        p = peers[state["current"]]
        other = next(pid for pid in peers if pid != state["current"])
        bad = [("BID", {"amount": True}), ("BID", {"amount": "10"}), ("BID", {}), ("BID", {"amount": 1.5}),
               ("BUILD", {"tile": "3"}), ("BUILD", {"tile": True}), ("MORTGAGE", {}),
               ("TRADE_OFFER", {"to": other, "give_tiles": list(range(29))}),
               ("TRADE_OFFER", {"to": other, "give_tiles": "1,3"}),
               ("TRADE_OFFER", {"to": other, "want_tiles": [1, False]}),
               ("TRADE_OFFER", {"to": other, "give_cash": 1.5}),
               ("TRADE_OFFER", {"to": True, "give_cash": 10}),
               ("TRADE_OFFER", {"give_cash": 10})]
        for mtype, data in bad:
            r = p.request(mtype, data)
            self.assertEqual((r["type"], r["data"]["code"]), ("ERROR", "BAD_REQUEST"), (mtype, data))
            time.sleep(0.06)                                   # rate limit
        r = p.request("ROLL", {"nonce": 12345})               # a bad nonce is NOT an error: replaced by ""
        self.assertEqual(r["type"], "OK")
        self.assertEqual(p.event("dice_proof")["nonce"], "")
        self.assertEqual(self.peer().request("BID", {"amount": 10})["data"]["code"], "NOT_JOINED")

    # ------------------------------------------------------------------ v2: fair dice (F10)
    def test_dice_proof_is_verifiable(self):
        peers, _, state = self.start_game_peers()
        commit_before = state["dice_commit"]
        self.assertEqual(len(commit_before), 64)
        p = peers[state["current"]]
        self.assertEqual(p.request("ROLL", {"nonce": "c0ffee"})["type"], "OK")
        batch = p.expect("EVENT", where=lambda m: any(e["kind"] == "dice_proof" for e in m["data"]["events"]))
        events = batch["data"]["events"]
        proof = next(e for e in events if e["kind"] == "dice_proof")
        self.assertEqual(proof["nonce"], "c0ffee")
        self.assertEqual(proof["commit"], commit_before)
        self.assertTrue(fairdice.verify(proof, expected_commit=commit_before))
        self.assertEqual([e["dice"] for e in events if e["kind"] == "dice"], proof["rolls"])
        self.assertEqual(events[-1]["kind"], "dice_proof")
        after = p.expect("STATE")["data"]
        self.assertNotEqual(after["dice_commit"], commit_before)     # a fresh seed for the next roll
        self.assertEqual(after["dice_commit"], fairdice.commit_of(self.server.fair.seed))
        self.assertTrue(self.cap.has("FAIRDICE reveal seed="))

    def test_net_client_verifies_dice_end_to_end(self):
        log, cap = test_logger(f"nc-fair-{self.port}")
        inbox = {"A": [], "B": []}
        clients = {n: net_client.NetworkClient("127.0.0.1", self.port, f"Fair{n}", log, inbox[n].append)
                   for n in ("A", "B")}

        def wait(cond, what, t=5.0):
            end = time.time() + t
            while not cond() and time.time() < end:
                time.sleep(0.03)
            self.assertTrue(cond(), what)

        try:
            for n, c in clients.items():
                c.forget_token()
                self.assertTrue(c.connect())
                wait(lambda c=c: c.player_id is not None, f"{n} joined")
            clients["A"].send("START")
            wait(lambda: any(m["type"] == "STATE" and m["data"]["state"] == "playing" for m in inbox["B"]),
                 "game started")
            cur = self.server.game.current_pid()
            roller = next(c for c in clients.values() if c.player_id == cur)
            roller.send("ROLL")                                    # nonce is added automatically
            wait(lambda: all(c.fair["verified"] >= 1 for c in clients.values()), "both verified the dice")
            for n, c in clients.items():
                self.assertEqual(c.fair["failed"], 0)
                self.assertTrue(c.fair["last_ok"])
                proofs = [e for m in inbox[n] if m["type"] == "EVENT" for e in m["data"]["events"]
                          if e["kind"] == "dice_proof"]
                self.assertTrue(proofs and all(e["verified"] is True for e in proofs))
                self.assertEqual(len(proofs[0]["nonce"]), 16)      # secrets.token_hex(8)
                self.assertGreater(c.stats["msgs_sent"], 0)
                self.assertGreater(c.stats["bytes_recv"], 1000)
                self.assertGreater(c.stats["msgs_recv"], 3)
                self.assertIsNotNone(c.stats["rtt_ms"])
            self.assertTrue(cap.has("FAIRDICE verified (with my nonce)"))
        finally:
            for c in clients.values():
                c.close()
                c.forget_token()

    def test_net_client_detects_a_forged_proof(self):
        log, cap = test_logger("nc-forged")
        c = net_client.NetworkClient("127.0.0.1", 1, "Forged", log, lambda m: None)
        fd = fairdice.FairDice()
        commit = fd.commit
        fd.begin("ab")
        d = fd.roll()
        good = dict(fd.reveal_if_used(), kind="dice_proof")
        cases = [
            (commit, [{"kind": "dice", "dice": list(d)}, dict(good)], True),
            ("11" * 32, [{"kind": "dice", "dice": list(d)}, dict(good)], False),       # other commit announced
            (commit, [{"kind": "dice", "dice": [d[0] % 6 + 1, d[1]]}, dict(good)], False),   # shown dice differ
            (commit, [dict(good, seed="00" * 32)], False),                             # fake seed
        ]
        for announced, events, ok in cases:
            c.fair["commit"] = announced
            c._check_fair_dice(events)
            self.assertIs(events[-1]["verified"], ok)
        self.assertEqual((c.fair["verified"], c.fair["failed"]), (1, 3))
        self.assertTrue(cap.has("FAIRDICE FAILED"))

    # ------------------------------------------------------------------ v2: STATE (F7) and stats (F13)
    def test_v2_state_fields_and_size(self):
        names = ("Arif", "Bithi", "Chaya", "Dipu", "Emon", "Fahim")          # a full room: biggest STATE
        peers, _, state = self.start_game_peers(names=names)
        for key in ("host_id", "version", "turn_seconds_left", "auction_seconds_left", "dice_commit",
                    "spectators", "locked"):
            self.assertIn(key, state)
        self.assertIsNone(state["auction_seconds_left"])
        self.assertEqual(state["spectators"], 0)
        self.assertFalse(state["locked"])
        if ENGINE_V2:
            for key in ("auction", "trade", "bank", "stats"):
                self.assertIn(key, state)
            self.assertEqual(len(state["stats"]["landings"]), 40)
        size = len(encode_frame(make_msg("STATE", 1, state)))
        self.assertLess(size, 32 * 1024, f"STATE is {size} bytes")

    def test_stats_counters_and_log_line(self):
        srv, port, cap = self.new_server(stats_interval=0.5)
        p = self.peer(port)
        p.hello("Stat")
        p.request("CHAT", {"text": "x"})
        deadline = time.time() + 3
        while not cap.has("STATS  conns=1 players=1") and time.time() < deadline:
            time.sleep(0.1)
        self.assertTrue(cap.has("STATS  conns=1 players=1"), [l for l in cap.lines if "STATS" in l])
        s = srv.stats_snapshot()
        self.assertGreaterEqual(s["msgs_in"], 2)
        self.assertGreaterEqual(s["msgs_out"], 3)
        self.assertGreater(s["bytes_out"], s["bytes_in"])

    # ------------------------------------------------------------------ v2: discovery (F15)
    def test_discovery_on_custom_port_reports_locked(self):
        dport = free_udp_port()
        srv, port, cap = self.new_server(no_discovery=False, discovery_port=dport, password="pw",
                                         name="DiscRoom")
        time.sleep(0.3)
        log, client_cap = test_logger("udp-discovery")
        found = net_client.discover_servers(log, timeout=1.5, port=dport)
        mine = [f for f in found if f.get("port") == port]
        self.assertTrue(mine, found)
        self.assertEqual({f["ip"] for f in mine}, {"127.0.0.1"})
        self.assertTrue(client_cap.has("UDP     discovery broadcast"))
        self.assertTrue(client_cap.has("UDP     found server 'DiscRoom'"))
        self.assertTrue(client_cap.has("UDP     discovery finished"))
        info = mine[0]
        self.assertEqual(info["name"], "DiscRoom")
        self.assertIs(info["locked"], True)
        self.assertEqual(info["version"], PROTOCOL_VERSION)
        self.assertEqual(info["state"], "lobby")
        self.assertTrue(cap.has(f"UDP discovery responder on port {dport}"))

    # ------------------------------------------------------------------ v2: auction (F7, F12)
    @needs_engine_v2
    def test_bid_and_pass_from_a_non_current_player(self):
        srv, port, cap = self.new_server(auction_seconds=30, turn_timeout=60)
        peers, _, _ = self.start_game_peers(port)
        cur = self.drive_to_buy(srv, peers)
        other = next(pid for pid in peers if pid != cur)
        self.assertEqual(peers[cur].request("DECLINE")["type"], "OK")
        start = peers[other].event("auction_start")
        st = peers[other].expect("STATE", where=lambda m: m["data"]["phase"] == "auction")["data"]
        self.assertIsNotNone(st["auction"])
        self.assertIn(st["auction_seconds_left"], range(25, 31))
        self.assertIsNone(st["turn_seconds_left"])                       # turn timer paused
        with srv.lock:
            self.assertIsNone(srv.turn_deadline)

        price = st["auction"]["min_next"]                                 # the opening bid is the price
        with srv.lock:
            self.assertEqual(price, srv.game.tiles[start["tile"]]["price"])
        r = peers[cur].request("BID", {"amount": price - 1})
        self.assertEqual(r["data"]["code"], "BID_TOO_LOW")
        r = peers[other].request("BID", {"amount": price})               # NOT this player's turn
        self.assertEqual(r["type"], "OK", r)
        self.assertEqual(peers[cur].event("bid")["amount"], price)
        r = peers[cur].request("BID", {"amount": price + 5})
        self.assertEqual(r["data"]["code"], "BID_TOO_LOW")
        self.assertEqual(peers[cur].request("PASS_AUCTION")["type"], "OK")
        won = peers[other].event("auction_won")                          # closed: only the high bidder is left
        self.assertEqual((won["pid"], won["amount"], won["tile"]), (other, price, start["tile"]))
        st = peers[other].expect("STATE", where=lambda m: m["data"]["auction"] is None)["data"]
        self.assertIsNone(st["auction_seconds_left"])
        self.assertIsNotNone(st["turn_seconds_left"])                    # turn timer restarted
        with srv.lock:
            self.assertEqual(srv.game.owner.get(start["tile"]), other)

    @needs_engine_v2
    def test_auction_is_closed_by_the_server_timer(self):
        srv, port, cap = self.new_server(auction_seconds=1, turn_timeout=60)
        peers, _, _ = self.start_game_peers(port)
        cur = self.drive_to_buy(srv, peers)
        t0 = time.time()
        self.assertEqual(peers[cur].request("DECLINE")["type"], "OK")
        none = peers[cur].event("auction_none", timeout=5)               # nobody bid
        self.assertGreaterEqual(time.time() - t0, 0.9)
        st = peers[cur].expect("STATE", where=lambda m: m["data"]["auction"] is None)["data"]
        self.assertIn(st["phase"], ("roll", "act"))
        with srv.lock:
            self.assertIsNone(srv.game.owner.get(none["tile"]))
        self.assertTrue(cap.has("AUCTION time is up"))

    @needs_engine_v2
    def test_bid_extends_the_auction_timer(self):
        srv, port, cap = self.new_server(auction_seconds=1, turn_timeout=60)
        srv.auction_extend = 2.5
        peers, _, _ = self.start_game_peers(port)
        cur = self.drive_to_buy(srv, peers)
        other = next(pid for pid in peers if pid != cur)
        t0 = time.time()
        with srv.lock:
            price = srv.game.tiles[srv.game.pending_buy]["price"]
        self.assertEqual(peers[cur].request("DECLINE")["type"], "OK")
        self.assertEqual(peers[other].request("BID", {"amount": price})["type"], "OK")
        won = peers[cur].event("auction_won", timeout=6)
        self.assertGreater(time.time() - t0, 2.0)                        # longer than the 1 s auction
        self.assertEqual(won["pid"], other)

    # ------------------------------------------------------------------ v2: trade (F7)
    @needs_engine_v2
    def test_trade_offer_accept_reject_cancel_over_the_network(self):
        peers, _, state = self.start_game_peers()
        cur = state["current"]
        other = next(pid for pid in peers if pid != cur)
        offer = {"to": other, "give_tiles": [], "give_cash": 100, "want_tiles": [], "want_cash": 0}

        self.assertEqual(peers[cur].request("TRADE_OFFER", offer)["type"], "OK")
        trade = peers[other].event("trade_offer")["trade"]
        self.assertEqual((trade["from"], trade["to"], trade["give_cash"]), (cur, other, 100))
        st = peers[other].expect("STATE", where=lambda m: m["data"]["trade"] is not None)["data"]
        self.assertEqual(st["trade"]["to"], other)
        self.assertEqual(peers[cur].request("TRADE_ACCEPT")["data"]["code"], "NOT_TRADE_TARGET")
        self.assertEqual(peers[other].request("TRADE_ACCEPT")["type"], "OK")    # not their turn: allowed
        peers[cur].event("trade_done")
        st = peers[cur].expect("STATE", where=lambda m: m["data"]["trade"] is None)["data"]
        cash = {p["id"]: p["cash"] for p in st["players"]}
        self.assertEqual((cash[cur], cash[other]), (1400, 1600))

        time.sleep(0.1)
        self.assertEqual(peers[cur].request("TRADE_OFFER", offer)["type"], "OK")
        self.assertEqual(peers[other].request("TRADE_REJECT")["type"], "OK")
        peers[cur].event("trade_rejected")
        self.assertEqual(peers[cur].request("TRADE_OFFER", offer)["type"], "OK")
        self.assertEqual(peers[other].request("TRADE_CANCEL")["data"]["code"], "NOT_TRADE_OWNER")
        self.assertEqual(peers[cur].request("TRADE_CANCEL")["type"], "OK")
        peers[other].event("trade_cancelled")

    # ------------------------------------------------------------------ v2: save / load (F11)
    @needs_engine_v2
    def test_save_and_load_resume_with_token_reconnect(self):
        tmp = tempfile.mkdtemp(prefix="dhoni-save-")
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, "game.json")
        srv1, port1, cap1 = self.new_server(save=path, turn_timeout=60)
        peers, welcomes, state = self.start_game_peers(port1)
        cur = state["current"]
        roll_seq = peers[cur].send("ROLL")
        self.assertEqual(peers[cur].expect("OK", where=lambda m: m.get("ref") == roll_seq)["type"], "OK")
        with srv1.lock:
            version_after_roll = srv1.version

        deadline = time.time() + 5                       # the monitor autosaves within ~2 s
        saved = None
        while time.time() < deadline:
            try:
                with open(path, encoding="utf-8") as f:
                    saved = json.load(f)
                if saved["version"] >= version_after_roll:
                    break
            except (OSError, ValueError):
                pass
            time.sleep(0.1)
        self.assertIsNotNone(saved, "no save file written")
        self.assertEqual((saved["format"], saved["format_version"], saved["protocol"]), ("dhoni-save", 1, 2))
        self.assertEqual(saved["game"]["state"], "playing")
        self.assertEqual(sorted(saved["tokens"].values()), sorted(peers))
        self.assertFalse(os.path.exists(path + ".tmp"))  # written atomically (tmp + os.replace)

        self.stop_server(srv1)                           # also writes a final save
        self.assertTrue(cap1.has("SAVE   shutdown"))
        with srv1.lock:
            expected_cur, expected_cash = srv1.game.current_pid(), {
                pid: p.cash for pid, p in srv1.game.players.items()}

        srv2, port2, cap2 = self.new_server(load=path, turn_timeout=60)
        with srv2.lock:
            g = srv2.game
            self.assertEqual(g.state, "playing")
            self.assertEqual(g.current_pid(), expected_cur)
            self.assertEqual({pid: p.cash for pid, p in g.players.items()}, expected_cash)
            self.assertTrue(all(not p.connected for p in g.players.values()))
            self.assertEqual(set(srv2.disconnected_at), set(peers))
            self.assertLessEqual(srv2.turn_deadline - time.monotonic(), server_module.DISCONNECTED_TURN_WAIT)
            self.assertEqual(srv2.save_path, srv1.save_path)       # keeps autosaving to the same file
        self.assertTrue(cap2.has("LOAD   resumed"))

        token = welcomes[cur]["data"]["token"]
        name = next(pl["name"] for pl in state["players"] if pl["id"] == cur)
        p2 = self.peer(port2)
        w = p2.hello(name, token=token)                  # same name -> same cid as before the crash
        self.assertEqual(w["type"], "WELCOME", w)
        self.assertTrue(w["data"]["reconnected"])
        self.assertEqual(w["data"]["player_id"], cur)
        st = p2.expect("STATE")["data"]
        self.assertGreater(st["version"], version_after_roll)
        # the same client retransmits its ROLL after the restart: answered from memory, not re-run
        dup = p2.request("ROLL", seq=roll_seq)
        self.assertEqual((dup["type"], dup["ref"]), ("OK", roll_seq))
        self.assertTrue(cap2.has("DUP"))


    @needs_engine_v2
    def test_load_mid_auction_restarts_the_auction_timer(self):
        tmp = tempfile.mkdtemp(prefix="dhoni-save-")
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, "auction.json")
        srv1, port1, _ = self.new_server(save=path, auction_seconds=30, turn_timeout=60)
        peers, _, _ = self.start_game_peers(port1)
        cur = self.drive_to_buy(srv1, peers)
        self.assertEqual(peers[cur].request("DECLINE")["type"], "OK")
        self.stop_server(srv1)
        srv2, port2, _ = self.new_server(load=path, auction_seconds=30, turn_timeout=60)
        with srv2.lock:
            self.assertEqual(srv2.game.phase, "auction")
            self.assertIsNone(srv2.turn_deadline)                 # turn timer paused
            self.assertIsNotNone(srv2.auction_deadline)
        s = self.peer(port2)
        self.assertEqual(s.hello("Watcher", spectate=True)["type"], "WELCOME")
        st = s.expect("STATE")["data"]
        self.assertIsNotNone(st["auction"])
        self.assertIn(st["auction_seconds_left"], range(25, 31))
        self.assertIsNone(st["turn_seconds_left"])

    def test_damaged_or_missing_save_file(self):
        tmp = tempfile.mkdtemp(prefix="dhoni-save-")
        self.addCleanup(shutil.rmtree, tmp, True)
        bad = os.path.join(tmp, "bad.json")
        with open(bad, "w", encoding="utf-8") as f:
            f.write('{"format": "dhoni-save", "format_version": 1, "game": {"state": "playing"}}')
        log, cap = test_logger("load-bad")
        with self.assertRaises(SystemExit):
            Server(server_args(free_port(), load=bad), log)
        with open(bad, encoding="utf-8") as f:
            self.assertIn('"playing"', f.read())                  # never overwritten
        with self.assertRaises(SystemExit):
            with open(bad, "w", encoding="utf-8") as f:
                f.write("not json at all")
            Server(server_args(free_port(), load=bad), log)
        srv = Server(server_args(free_port(), load=os.path.join(tmp, "missing.json")), log)
        self.assertEqual(srv.game.state, "lobby")                  # missing file: a fresh room
        self.assertTrue(cap.has("does not exist"))


class ClientWatchdogTest(unittest.TestCase):
    def test_silent_server_triggers_reconnect_with_token(self):
        """A fake server answers HELLO and then goes silent (like a dead Wi-Fi link).
        The client's watchdog must drop the link and reconnect with its saved token."""
        port = free_port()
        lsock = socket.socket()
        lsock.bind(("127.0.0.1", port))
        lsock.listen(2)
        hellos = []

        def fake_server():
            for n in range(2):
                conn, _ = lsock.accept()
                msg, _ = recv_frame(conn)
                hellos.append(msg["data"])
                conn.sendall(encode_frame(make_msg("WELCOME", 1, {"player_id": 7, "token": "tok123"}, ref=msg["seq"])))
                if n == 1:
                    time.sleep(0.5)
                    conn.close()
                # first connection: stay silent and keep it open
                globals().setdefault("_keep", []).append(conn)

        threading.Thread(target=fake_server, daemon=True).start()
        old = net_client.HEARTBEAT_TIMEOUT
        net_client.HEARTBEAT_TIMEOUT = 2.0
        log = logging.getLogger("test.watchdog")
        log.addHandler(logging.NullHandler())
        log.propagate = False
        c = net_client.NetworkClient("127.0.0.1", port, "WatchdogTest", log, on_message=lambda m: None)
        c.forget_token()
        try:
            self.assertTrue(c.connect())
            deadline = time.time() + 8
            while len(hellos) < 2 and time.time() < deadline:
                time.sleep(0.1)
            self.assertEqual(len(hellos), 2, "client did not reconnect after the server went silent")
            self.assertIsNone(hellos[0]["token"])
            self.assertEqual(hellos[1]["token"], "tok123")      # resumed with the saved token
            self.assertEqual(hellos[1]["cid"], hellos[0]["cid"])  # same process -> server can dedupe
            while c.stats["reconnects"] < 1 and time.time() < deadline:
                time.sleep(0.05)
            self.assertGreaterEqual(c.stats["reconnects"], 1)
        finally:
            net_client.HEARTBEAT_TIMEOUT = old
            c.closing = True
            c.forget_token()
            c._drop_socket()
            for s in globals().get("_keep", []):
                s.close()
            lsock.close()


if __name__ == "__main__":
    unittest.main()
