"""
Tests for tools/netem_proxy.py (the network impairment proxy, F19).

Each test starts tiny TCP servers on ephemeral ports in background threads and
a Proxy in-process, then checks what a client sees through the proxy.

    python -m unittest tests.test_proxy -v
"""
import os
import socket
import statistics
import sys
import threading
import time
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

from common import encode_frame, make_msg, recv_frame  # noqa: E402
import netem_proxy  # noqa: E402
from netem_proxy import Proxy, parse_hostport, parse_script  # noqa: E402

PAYLOAD = 200 * 1024


def recv_all(sock: socket.socket, n: int, timeout: float = 10.0) -> bytes:
    sock.settimeout(timeout)
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(min(65536, n - len(buf)))
        if not chunk:
            break
        buf += chunk
    return bytes(buf)


class TinyServer:
    """Accepts connections on 127.0.0.1:<ephemeral> and runs `handler(conn)` per connection."""

    def __init__(self, handler):
        self.handler = handler
        self.lsock = socket.socket()
        self.lsock.bind(("127.0.0.1", 0))
        self.lsock.listen(8)
        self.lsock.settimeout(0.3)
        self.port = self.lsock.getsockname()[1]
        self.running = True
        self.conns = []
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while self.running:
            try:
                conn, _ = self.lsock.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            conn.settimeout(None)
            self.conns.append(conn)
            threading.Thread(target=self._run, args=(conn,), daemon=True).start()

    def _run(self, conn):
        try:
            self.handler(conn)
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def stop(self):
        self.running = False
        self.lsock.close()
        for c in self.conns:
            try:
                c.close()
            except OSError:
                pass


def echo_handler(conn):
    while True:
        data = conn.recv(65536)
        if not data:
            return                      # client half-closed: finish, close -> FIN back
        conn.sendall(data)


class ProxyTestCase(unittest.TestCase):
    def start_server(self, handler):
        srv = TinyServer(handler)
        self.addCleanup(srv.stop)
        return srv

    def start_proxy(self, srv, **kw):
        proxy = Proxy(("127.0.0.1", 0), ("127.0.0.1", srv.port), **kw)
        host, port = proxy.start()
        self.addCleanup(proxy.stop)
        return proxy, port

    def connect(self, port):
        sock = socket.create_connection(("127.0.0.1", port), timeout=5)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.addCleanup(sock.close)
        return sock

    def wait_links(self, proxy, n, timeout=3.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if len(proxy.links) == n:
                return
            time.sleep(0.02)
        self.fail(f"expected {n} open proxied connection(s), have {len(proxy.links)}")

    def echo_rtt(self, sock, msg=b"ping"):
        t0 = time.perf_counter()
        sock.sendall(msg)
        self.assertEqual(recv_all(sock, len(msg)), msg)
        return (time.perf_counter() - t0) * 1000


class TestForwarding(ProxyTestCase):
    def test_echo_200kb_integrity(self):
        """200 KB of random bytes go client->server->client unchanged."""
        srv = self.start_server(echo_handler)
        _, port = self.start_proxy(srv)
        sock = self.connect(port)
        data = os.urandom(PAYLOAD)
        sender = threading.Thread(target=sock.sendall, args=(data,), daemon=True)
        sender.start()                  # send and receive at the same time (no deadlock)
        got = recv_all(sock, PAYLOAD)
        sender.join(5)
        self.assertEqual(len(got), PAYLOAD)
        self.assertEqual(got, data)

    def test_both_directions_independent_200kb(self):
        """Server and client each send their own 200 KB at the same time."""
        server_data = os.urandom(PAYLOAD)
        received = {}

        def handler(conn):
            t = threading.Thread(target=conn.sendall, args=(server_data,), daemon=True)
            t.start()
            received["data"] = recv_all(conn, PAYLOAD)
            t.join(5)
            received["done"] = True

        srv = self.start_server(handler)
        proxy, port = self.start_proxy(srv)
        sock = self.connect(port)
        client_data = os.urandom(PAYLOAD)
        threading.Thread(target=sock.sendall, args=(client_data,), daemon=True).start()
        got = recv_all(sock, PAYLOAD)
        end = time.monotonic() + 5
        while "done" not in received and time.monotonic() < end:
            time.sleep(0.02)
        self.assertEqual(got, server_data)
        self.assertEqual(received.get("data"), client_data)

    def test_jitter_never_reorders_frames(self):
        """300 length-prefixed protocol frames survive delay+jitter in order (TCP semantics)."""
        srv = self.start_server(echo_handler)
        _, port = self.start_proxy(srv, delay_ms=3, jitter_ms=25)
        sock = self.connect(port)

        def send_frames():
            for i in range(1, 301):
                sock.sendall(encode_frame(make_msg("CHAT", i, {"text": "x" * (i % 50)})))
                if i % 20 == 0:
                    time.sleep(0.005)   # several separate chunks, each with its own jitter
        threading.Thread(target=send_frames, daemon=True).start()
        sock.settimeout(10)
        seqs = [recv_frame(sock)[0]["seq"] for _ in range(300)]
        self.assertEqual(seqs, list(range(1, 301)))

    def test_half_close_is_forwarded(self):
        """Client FIN reaches the server; the server's reply and FIN come back."""
        srv = self.start_server(echo_handler)
        proxy, port = self.start_proxy(srv)
        sock = self.connect(port)
        sock.sendall(b"last words")
        sock.shutdown(socket.SHUT_WR)
        self.assertEqual(recv_all(sock, 100, timeout=3), b"last words")   # then EOF
        self.wait_links(proxy, 0)

    def test_target_down_closes_client(self):
        dead = socket.socket()
        dead.bind(("127.0.0.1", 0))
        dead_port = dead.getsockname()[1]
        dead.close()                    # nothing listens here any more
        proxy = Proxy(("127.0.0.1", 0), ("127.0.0.1", dead_port))
        _, port = proxy.start()
        self.addCleanup(proxy.stop)
        sock = self.connect(port)
        sock.settimeout(8)
        try:
            self.assertEqual(sock.recv(10), b"")
        except ConnectionError:
            pass                        # RST is the expected outcome


class TestImpairments(ProxyTestCase):
    def test_added_delay(self):
        """--delay 150 adds ~150 ms each way -> echo round trip ~300 ms."""
        srv = self.start_server(echo_handler)
        proxy, port = self.start_proxy(srv)
        sock = self.connect(port)
        base = statistics.median(self.echo_rtt(sock) for _ in range(5))
        proxy.set_delay(150)
        delayed = statistics.median(self.echo_rtt(sock) for _ in range(5))
        self.assertLess(base, 60, f"baseline RTT {base:.1f} ms")
        self.assertGreaterEqual(delayed, 290, f"delayed RTT {delayed:.1f} ms")
        self.assertLess(delayed, 300 + 150, f"delayed RTT {delayed:.1f} ms")

    def test_cut_resets_client_quickly(self):
        srv = self.start_server(echo_handler)
        proxy, port = self.start_proxy(srv)
        sock = self.connect(port)
        self.echo_rtt(sock)
        self.wait_links(proxy, 1)
        t0 = time.monotonic()
        self.assertEqual(proxy.cut(), 1)
        sock.settimeout(3)
        try:
            data = sock.recv(10)
            self.assertEqual(data, b"")
        except ConnectionError:
            pass                        # usually ConnectionResetError (RST) - also fine
        self.assertLess(time.monotonic() - t0, 1.0)
        self.wait_links(proxy, 0)

    def test_freeze_stalls_then_resumes_in_order(self):
        """Upstream: data sent during a freeze is held, then delivered in order."""
        srv = self.start_server(echo_handler)
        proxy, port = self.start_proxy(srv)
        sock = self.connect(port)
        self.echo_rtt(sock)
        t0 = time.monotonic()
        proxy.freeze(1.5)
        self.assertTrue(proxy.frozen)
        for part in (b"A1", b"B2", b"C3"):
            sock.sendall(part)
            time.sleep(0.1)
        sock.settimeout(1.0)
        with self.assertRaises(socket.timeout):     # nothing gets through while frozen
            sock.recv(10)
        got = recv_all(sock, 6, timeout=3)
        elapsed = time.monotonic() - t0
        self.assertEqual(got, b"A1B2C3")
        self.assertGreaterEqual(elapsed, 1.4)
        self.assertLess(elapsed, 2.5)
        self.assertFalse(proxy.frozen)
        self.assertLess(self.echo_rtt(sock), 100)   # normal service afterwards

    def test_freeze_buffers_downstream_without_loss(self):
        """Downstream: a server ticking every 50 ms; ticks pause during the freeze, none is lost."""
        def ticker(conn):
            for i in range(1, 61):
                conn.sendall(encode_frame(make_msg("PING", i, {"t": time.time()})))
                time.sleep(0.05)

        srv = self.start_server(ticker)
        proxy, port = self.start_proxy(srv)
        sock = self.connect(port)
        sock.settimeout(5)
        arrivals = []
        for _ in range(5):
            arrivals.append((recv_frame(sock)[0]["seq"], time.monotonic()))
        proxy.freeze(1.0)
        while len(arrivals) < 40:
            arrivals.append((recv_frame(sock)[0]["seq"], time.monotonic()))
        seqs = [s for s, _ in arrivals]
        self.assertEqual(seqs, list(range(1, 41)))   # in order, nothing lost
        biggest_gap = max(b[1] - a[1] for a, b in zip(arrivals, arrivals[1:]))
        self.assertGreaterEqual(biggest_gap, 0.85)


class TestCommands(unittest.TestCase):
    def test_parse_script_and_hostport(self):
        self.assertEqual(parse_script("5:freeze 20; 40:cut"), [(5.0, "freeze 20"), (40.0, "cut")])
        self.assertEqual(parse_script("40:cut;2.5:delay 100;"), [(2.5, "delay 100"), (40.0, "cut")])
        with self.assertRaises(ValueError):
            parse_script("freeze 20")
        self.assertEqual(parse_hostport("0.0.0.0:5060"), ("0.0.0.0", 5060))
        self.assertEqual(parse_hostport("6301"), ("127.0.0.1", 6301))

    def test_text_commands(self):
        p = Proxy(("127.0.0.1", 0), ("127.0.0.1", 9))
        p.start()
        self.addCleanup(p.stop)
        self.assertIsNone(p.command("delay 120"))
        self.assertEqual(p.delay_ms, 120)
        self.assertIsNone(p.command("jitter 30"))
        self.assertEqual(p.jitter_ms, 30)
        self.assertIn("delay 120 ms", p.command("status"))
        self.assertIn("freeze N", p.command("help"))
        self.assertIn("unknown", p.command("bogus"))
        self.assertIn("usage", p.command("delay abc"))
        self.assertEqual(p.command("quit"), "quit")
        p.command("freeze 5")
        self.assertTrue(p.frozen)
        p.command("freeze 0")
        self.assertFalse(p.frozen)

    def test_help_text_lists_all_commands(self):
        for cmd in ("freeze", "cut", "delay", "jitter", "status", "help", "quit"):
            self.assertIn(cmd, netem_proxy.HELP)


if __name__ == "__main__":
    unittest.main()
