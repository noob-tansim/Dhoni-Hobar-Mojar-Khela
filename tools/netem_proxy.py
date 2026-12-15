"""
tools/netem_proxy.py - a small "network impairment" TCP proxy for live demos (F19).

It sits between the game clients and the server and makes the network worse
ON PURPOSE, so you can show on stage that the reliability features work:

    client  --->  netem_proxy (listen 5060)  --->  server (5050)

    python tools/netem_proxy.py --listen 0.0.0.0:5060 --target 127.0.0.1:5050 --delay 150 --jitter 50
    python tools/netem_proxy.py --listen 127.0.0.1:6301 --target 127.0.0.1:6300 --script "5:freeze 20; 40:cut"

Clients then connect to the proxy's port instead of the server's port.

Commands (type them in the proxy window, or schedule them with --script "SECONDS:COMMAND; ..."):
    freeze N     stall BOTH directions of every connection for N seconds (simulated Wi-Fi drop).
                 Data is buffered, not lost; after N s it is delivered in the original order.
                 With N >= 15 the game's heartbeat timeout fires on both sides. "freeze 0" ends it.
    cut          abort every connection at once (TCP RST when possible) = a hard network failure
    delay MS     one-way delay added to every chunk (both directions)
    jitter MS    random extra delay 0..MS per chunk (never reorders bytes)
    status       show settings and open connections
    help         this text
    quit         stop the proxy

Why it never reorders: TCP guarantees in-order delivery, so a proxy that reordered
bytes would break the protocol in a way a real network never can. Each direction is
a FIFO queue; a chunk's release time is max(arrival + delay + jitter, previous release).

Only the standard library is used. Works on Python 3.10+.
"""
from __future__ import annotations

import argparse
import collections
import logging
import random
import socket
import struct
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:  # common.py is the project's shared module; the proxy only needs its logger
    from common import make_logger
except Exception:  # pragma: no cover - keeps the tool usable even if common.py is broken
    make_logger = None

CHUNK = 64 * 1024               # bytes per recv()
MAX_BUFFER = 8 * 1024 * 1024    # per direction; above this the reader waits (back-pressure)

_EOF = "EOF"                    # queue markers (bytes objects are data)
_RESET = "RESET"

HELP = __doc__.split("Commands", 1)[1].split("Why it never", 1)[0].strip("\n")


def parse_hostport(text: str, default_host: str = "127.0.0.1") -> tuple[str, int]:
    """'0.0.0.0:5060' -> ('0.0.0.0', 5060); '5060' -> (default_host, 5060)."""
    host, sep, port = text.rpartition(":")
    if not sep:
        host, port = default_host, text
    try:
        return host or default_host, int(port)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected HOST:PORT, got {text!r}") from None


def parse_script(text: str) -> list[tuple[float, str]]:
    """'5:freeze 20; 40:cut' -> [(5.0, 'freeze 20'), (40.0, 'cut')] (sorted by time)."""
    steps = []
    for part in text.split(";"):
        part = part.strip()
        if not part:
            continue
        when, sep, cmd = part.partition(":")
        if not sep or not cmd.strip():
            raise ValueError(f"bad script step {part!r} (expected SECONDS:COMMAND)")
        steps.append((float(when), cmd.strip()))
    return sorted(steps, key=lambda s: s[0])


def _abort_socket(sock: socket.socket) -> None:
    """Close with SO_LINGER = (on, 0 s): the OS sends RST instead of FIN.
    That is how a peer experiences a sudden network failure ("connection reset")."""
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("hh", 1, 0))
    except OSError:
        pass
    try:
        sock.close()
    except OSError:
        pass


class Pipe:
    """One direction of one connection: src socket -> FIFO queue -> dst socket.

    A reader thread receives chunks and stamps each with its release time.
    A writer thread sends a chunk only when its release time has passed AND the
    proxy is not frozen. Two threads per direction keep the code simple: a slow
    or frozen writer never stops the reader from draining the source socket.
    """

    def __init__(self, link: "Link", src: socket.socket, dst: socket.socket, label: str):
        self.link, self.src, self.dst, self.label = link, src, dst, label
        self.cond = threading.Condition()
        self.queue: collections.deque = collections.deque()   # (release_time, bytes | marker)
        self.buffered = 0
        self.last_release = 0.0
        self.bytes_in = 0
        self.bytes_out = 0
        self.done = False

    def start(self) -> None:
        name = f"proxy-{self.link.cid}-{self.label}"
        threading.Thread(target=self._reader, name=name + "-rx", daemon=True).start()
        threading.Thread(target=self._writer, name=name + "-tx", daemon=True).start()

    def wake(self) -> None:
        with self.cond:
            self.cond.notify_all()

    def _push(self, item) -> None:
        proxy = self.link.proxy
        delay = proxy.delay_ms / 1000.0
        if proxy.jitter_ms > 0:
            delay += random.uniform(0, proxy.jitter_ms / 1000.0)
        with self.cond:
            # never earlier than the previous chunk -> byte order is preserved
            release = max(time.monotonic() + delay, self.last_release)
            self.last_release = release
            self.queue.append((release, item))
            if isinstance(item, bytes):
                self.buffered += len(item)
                self.bytes_in += len(item)
            self.cond.notify_all()

    def _reader(self) -> None:
        marker = _EOF
        try:
            while not self.link.dead:
                with self.cond:                      # back-pressure during a long freeze
                    while self.buffered > MAX_BUFFER and not self.link.dead:
                        self.cond.wait(0.5)
                data = self.src.recv(CHUNK)
                if not data:
                    break                            # orderly FIN from this side
                self._push(data)
        except OSError:
            marker = _RESET                          # RST or local abort
        if not self.link.dead:
            self._push(marker)

    def _next_item(self):
        """Block until the head of the queue may be released; return a list of items."""
        proxy = self.link.proxy
        with self.cond:
            while True:
                if self.link.dead:
                    return None
                if self.queue:
                    now = time.monotonic()
                    gate = max(self.queue[0][0], proxy.frozen_until)
                    if now >= gate:
                        break
                    self.cond.wait(min(gate - now, 0.5))
                else:
                    self.cond.wait(0.5)
            # release every chunk that is already due (fewer sendall() calls)
            items, now = [], time.monotonic()
            while self.queue and self.queue[0][0] <= now and now >= proxy.frozen_until:
                _, item = self.queue.popleft()
                items.append(item)
                if not isinstance(item, bytes):
                    break                            # a marker ends the batch
            for item in items:
                if isinstance(item, bytes):
                    self.buffered -= len(item)
            self.cond.notify_all()                   # wake a reader waiting on back-pressure
            return items

    def _writer(self) -> None:
        try:
            while True:
                items = self._next_item()
                if items is None:
                    return
                data = b"".join(i for i in items if isinstance(i, bytes))
                if data:
                    self.dst.sendall(data)
                    self.bytes_out += len(data)
                marker = items[-1] if not isinstance(items[-1], bytes) else None
                if marker == _EOF:
                    # half-close: tell the other side "no more data from this direction"
                    self.link.proxy.log.info(f"FIN    #{self.link.cid} {self.label} (forwarded after "
                                             f"{self.bytes_out} B)")
                    try:
                        self.dst.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass
                    return
                if marker == _RESET:
                    self.link.abort(f"{self.label}: connection reset by peer")
                    return
        except OSError as e:
            self.link.abort(f"{self.label}: send failed ({e})")
        finally:
            self.done = True
            self.link.pipe_finished()


class Link:
    """One proxied TCP connection = two Pipes (client->server and server->client)."""

    def __init__(self, proxy: "Proxy", cid: int, client: socket.socket, upstream: socket.socket, peer):
        self.proxy, self.cid, self.peer = proxy, cid, peer
        self.client, self.upstream = client, upstream
        self.dead = False
        self.closed = False
        self.started = time.monotonic()
        self._lock = threading.Lock()
        self.up = Pipe(self, client, upstream, "client->server")
        self.down = Pipe(self, upstream, client, "server->client")

    def start(self) -> None:
        self.up.start()
        self.down.start()

    def wake(self) -> None:
        self.up.wake()
        self.down.wake()

    def pipe_finished(self) -> None:
        if self.up.done and self.down.done:
            self._close("closed normally")

    def abort(self, reason: str) -> None:
        """Hard close of both sockets (RST), e.g. for 'cut' or when one side reset."""
        with self._lock:
            if self.dead:
                return
            self.dead = True
        self.proxy.log.warning(f"ABORT  #{self.cid}: {reason}")
        _abort_socket(self.client)
        _abort_socket(self.upstream)
        self.wake()
        self._close("aborted")

    def _close(self, how: str) -> None:
        with self._lock:
            if self.closed:
                return
            self.closed = self.dead = True
        for s in (self.client, self.upstream):
            try:
                s.close()
            except OSError:
                pass
        self.wake()
        self.proxy.forget(self)
        self.proxy.log.info(
            f"CLOSE  #{self.cid} {how}: client->server {self.up.bytes_out} B, "
            f"server->client {self.down.bytes_out} B, {time.monotonic() - self.started:.1f} s")

    def describe(self) -> str:
        return (f"#{self.cid} {self.peer[0]}:{self.peer[1]}  c->s {self.up.bytes_out} B "
                f"(queued {self.up.buffered} B)  s->c {self.down.bytes_out} B "
                f"(queued {self.down.buffered} B)  age {time.monotonic() - self.started:.0f} s")


class Proxy:
    """The proxy itself. Usable in-process (tests) or from the command line.

        p = Proxy(("127.0.0.1", 0), ("127.0.0.1", 5050), delay_ms=100)
        host, port = p.start()      # port 0 -> the OS picks a free port
        p.freeze(3); p.cut(); p.stop()
    """

    def __init__(self, listen: tuple[str, int], target: tuple[str, int], delay_ms: float = 0,
                 jitter_ms: float = 0, log: logging.Logger | None = None):
        self.listen_addr, self.target = listen, target
        self.delay_ms, self.jitter_ms = max(0.0, float(delay_ms)), max(0.0, float(jitter_ms))
        if log is None:
            log = logging.getLogger("dhoni.proxy.silent")
            log.addHandler(logging.NullHandler())
            log.propagate = False
        self.log = log
        self.frozen_until = 0.0          # time.monotonic() until which nothing is forwarded
        self._freeze_gen = 0
        self.links: dict[int, Link] = {}
        self._links_lock = threading.Lock()
        self._next_cid = 0
        self._lsock: socket.socket | None = None
        self._running = False
        self._accept_thread: threading.Thread | None = None
        self.started_at = time.monotonic()

    # ------------------------------------------------------------ lifecycle
    def start(self) -> tuple[str, int]:
        lsock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if sys.platform != "win32":     # on Windows SO_REUSEADDR would allow port stealing
            lsock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        lsock.bind(self.listen_addr)
        lsock.listen(16)
        lsock.settimeout(0.5)            # so stop()/Ctrl+C are noticed quickly on Windows
        self._lsock, self._running = lsock, True
        self.started_at = time.monotonic()
        self.address = lsock.getsockname()[:2]
        self.log.info(f"LISTEN {self.address[0]}:{self.address[1]} -> target {self.target[0]}:{self.target[1]}"
                      f"  (delay {self.delay_ms:.0f} ms, jitter {self.jitter_ms:.0f} ms)")
        self._accept_thread = threading.Thread(target=self._accept_loop, name="proxy-accept", daemon=True)
        self._accept_thread.start()
        return self.address

    def stop(self) -> None:
        self._running = False
        if self._lsock:
            try:
                self._lsock.close()
            except OSError:
                pass
        for link in self._all_links():
            link.abort("proxy stopping")
        if self._accept_thread and self._accept_thread is not threading.current_thread():
            self._accept_thread.join(timeout=2)
        self.log.info("STOP   proxy stopped")

    def _accept_loop(self) -> None:
        while self._running:
            try:
                client, peer = self._lsock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            client.settimeout(None)
            self._next_cid += 1
            cid = self._next_cid
            self.log.info(f"ACCEPT #{cid} from {peer[0]}:{peer[1]}")
            threading.Thread(target=self._open_link, args=(cid, client, peer),
                             name=f"proxy-connect-{cid}", daemon=True).start()

    def _open_link(self, cid: int, client: socket.socket, peer) -> None:
        try:
            t0 = time.monotonic()
            upstream = socket.create_connection(self.target, timeout=5)
            upstream.settimeout(None)
        except OSError as e:
            self.log.error(f"CONNECT #{cid} -> target {self.target[0]}:{self.target[1]} FAILED: {e}"
                           " (closing the client with RST)")
            _abort_socket(client)
            return
        for s in (client, upstream):
            # game messages are tiny; Nagle's algorithm would add its own hidden delay
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        local = upstream.getsockname()
        self.log.info(f"CONNECT #{cid} -> target {self.target[0]}:{self.target[1]} ok "
                      f"(from {local[0]}:{local[1]}, {(time.monotonic() - t0) * 1000:.1f} ms)")
        link = Link(self, cid, client, upstream, peer)
        with self._links_lock:
            if not self._running:
                link.abort("proxy stopping")
                return
            self.links[cid] = link
        link.start()

    def forget(self, link: Link) -> None:
        with self._links_lock:
            self.links.pop(link.cid, None)

    def _all_links(self) -> list[Link]:
        with self._links_lock:
            return list(self.links.values())

    # ------------------------------------------------------------ impairments
    def set_delay(self, ms: float) -> None:
        self.delay_ms = max(0.0, float(ms))
        self.log.info(f"DELAY  now {self.delay_ms:.0f} ms one-way (applies to new data)")

    def set_jitter(self, ms: float) -> None:
        self.jitter_ms = max(0.0, float(ms))
        self.log.info(f"JITTER now 0..{self.jitter_ms:.0f} ms extra per chunk (order is kept)")

    def freeze(self, seconds: float) -> None:
        """Stall every direction of every connection (existing and new) for `seconds`."""
        seconds = max(0.0, float(seconds))
        now = time.monotonic()
        self._freeze_gen += 1
        gen = self._freeze_gen
        if seconds == 0:
            self.frozen_until = 0.0
            self.log.warning("FREEZE end (cancelled): forwarding resumes")
            for link in self._all_links():
                link.wake()
            return
        self.frozen_until = max(self.frozen_until, now + seconds)
        self.log.warning(f"FREEZE start: stalling ALL traffic for {seconds:.0f} s "
                         f"({len(self.links)} connection(s); data is buffered, not dropped)")
        threading.Thread(target=self._freeze_end_logger, args=(gen, now), name="proxy-freeze",
                         daemon=True).start()

    def _freeze_end_logger(self, gen: int, began: float) -> None:
        while self._running and time.monotonic() < self.frozen_until:
            time.sleep(min(0.2, max(0.0, self.frozen_until - time.monotonic())))
        if gen != self._freeze_gen or not self._running:
            return                       # replaced by a newer freeze/unfreeze
        queued = sum(l.up.buffered + l.down.buffered for l in self._all_links())
        self.log.warning(f"FREEZE end after {time.monotonic() - began:.1f} s: forwarding resumes "
                         f"({queued} B were queued)")
        for link in self._all_links():
            link.wake()

    @property
    def frozen(self) -> bool:
        return time.monotonic() < self.frozen_until

    def cut(self) -> int:
        links = self._all_links()
        self.log.warning(f"CUT    aborting {len(links)} connection(s) with RST")
        for link in links:
            link.abort("cut by operator")
        return len(links)

    def status(self) -> str:
        lines = [f"listen {self.address[0]}:{self.address[1]} -> {self.target[0]}:{self.target[1]}; "
                 f"delay {self.delay_ms:.0f} ms, jitter {self.jitter_ms:.0f} ms, "
                 + (f"FROZEN for {self.frozen_until - time.monotonic():.1f} s more" if self.frozen
                    else "not frozen")]
        links = self._all_links()
        lines.append(f"{len(links)} open connection(s)")
        lines += ["  " + l.describe() for l in links]
        return "\n".join(lines)

    # ------------------------------------------------------------ commands
    def command(self, line: str) -> str | None:
        """Run one text command. Returns text to show, or 'quit'."""
        parts = line.strip().split()
        if not parts:
            return None
        cmd, args = parts[0].lower(), parts[1:]
        try:
            if cmd == "freeze":
                self.freeze(float(args[0]) if args else 20)
            elif cmd == "unfreeze":
                self.freeze(0)
            elif cmd == "cut":
                self.cut()
            elif cmd == "delay":
                self.set_delay(float(args[0]))
            elif cmd == "jitter":
                self.set_jitter(float(args[0]))
            elif cmd == "status":
                return self.status()
            elif cmd in ("help", "?"):
                return HELP
            elif cmd in ("quit", "exit", "q"):
                return "quit"
            else:
                return f"unknown command {cmd!r} - type 'help'"
        except (IndexError, ValueError):
            return f"usage error in {line.strip()!r} - type 'help'"
        return None

    def run_script(self, steps: list[tuple[float, str]]) -> None:
        """Run scheduled commands, times measured from proxy start (in a background thread)."""
        def worker():
            for when, cmd in steps:
                wait = self.started_at + when - time.monotonic()
                while wait > 0 and self._running:
                    time.sleep(min(wait, 0.25))
                    wait = self.started_at + when - time.monotonic()
                if not self._running:
                    return
                self.log.info(f"SCRIPT t={when:g}s: {cmd}")
                out = self.command(cmd)
                if out == "quit":
                    self._running = False
                elif out:
                    self.log.info(out)
        threading.Thread(target=worker, name="proxy-script", daemon=True).start()


def _stdin_loop(proxy: Proxy) -> None:
    """Read commands from the keyboard (daemon thread) until 'quit' or EOF.

    The MAIN thread only sleeps in a loop: on Windows, Ctrl+C is delivered reliably
    to a sleeping main thread, but not to one blocked inside input()."""
    while proxy._running:
        try:
            line = sys.stdin.readline()
        except (OSError, ValueError):
            return
        if not line:
            return                       # EOF: no console (background run) - keep proxying
        out = proxy.command(line)
        if out == "quit":
            proxy._running = False
            return
        if out:
            print(out, flush=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="TCP impairment proxy for the Dhoni game: delay, jitter, freeze (Wi-Fi stall) and cut.",
        epilog="Example: python tools/netem_proxy.py --listen 0.0.0.0:5060 --target 127.0.0.1:5050 "
               "--delay 100 --script \"10:freeze 20; 60:cut\"")
    ap.add_argument("--listen", type=parse_hostport, default=("0.0.0.0", 5060),
                    help="HOST:PORT the clients connect to (default 0.0.0.0:5060)")
    ap.add_argument("--target", type=parse_hostport, default=("127.0.0.1", 5050),
                    help="HOST:PORT of the real server (default 127.0.0.1:5050)")
    ap.add_argument("--delay", type=float, default=0, help="one-way delay in ms (both directions)")
    ap.add_argument("--jitter", type=float, default=0, help="random extra delay 0..MS per chunk")
    ap.add_argument("--script", default="", help='timed commands, e.g. "5:freeze 20; 40:cut; 60:quit"')
    ap.add_argument("--no-stdin", action="store_true", help="ignore the keyboard (for background runs)")
    ap.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    args = ap.parse_args(argv)
    try:
        steps = parse_script(args.script) if args.script else []
    except ValueError as e:
        ap.error(str(e))

    if make_logger is not None:
        log = make_logger("PROXY", verbose=args.verbose)
    else:
        logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)-5s | PROXY  | %(message)s")
        log = logging.getLogger("PROXY")
    proxy = Proxy(args.listen, args.target, args.delay, args.jitter, log)
    try:
        proxy.start()
    except OSError as e:
        log.error(f"cannot listen on {args.listen[0]}:{args.listen[1]}: {e}")
        return 1
    log.info("Clients must connect to the PROXY port. Type 'help' for commands, Ctrl+C to stop.")
    if steps:
        proxy.run_script(steps)
    if not args.no_stdin:
        threading.Thread(target=_stdin_loop, args=(proxy,), name="proxy-stdin", daemon=True).start()
    try:
        while proxy._running:            # stops on 'quit' (keyboard or script) or Ctrl+C
            time.sleep(0.25)
    except KeyboardInterrupt:
        log.info("Ctrl+C - stopping")
    finally:
        proxy.stop()
        time.sleep(0.2)                  # let the queued log lines reach the console/file
    return 0


if __name__ == "__main__":
    sys.exit(main())
