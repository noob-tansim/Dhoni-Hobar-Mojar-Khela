"""Loopback integration test: five clients, one spectator and a real TCP server."""
import logging
import sys
import tempfile
import threading
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import net_client
from practice import LocalRoom


def run(count=5, rounds=25, timeout=240):
    log = logging.getLogger("match")
    room = LocalRoom(rounds=rounds, players=count, delay=.06, log=log)
    observed = Counter()
    done = threading.Event()

    def observe(msg):
        if msg["type"] == "EVENT":
            observed.update(e["kind"] for e in msg["data"]["events"])
        if msg["type"] == "GAME_OVER":
            done.set()

    with tempfile.TemporaryDirectory() as tmp:
        old = net_client.SESSION_DIR
        net_client.SESSION_DIR = Path(tmp)
        try:
            port = room.start()
            watcher = net_client.NetworkClient("127.0.0.1", port, "Gallery", log, observe, spectate=True)
            if not watcher.connect():
                raise RuntimeError("spectator could not connect")
            start = time.monotonic()
            for i in range(count):
                room.add_bot(f"Player{i+1}")
            if not done.wait(timeout):
                raise TimeoutError(f"Match stalled at {room.server.game.snapshot()}")
            game = room.server.game
            print(f"TCP {port}, {count} players, {game.round} rounds in {time.monotonic() - start:.1f}s")
            print(f"Winner {game.winner}, events {dict(observed)}")
            print("Spectator proof checks", watcher.fair)
            if (game.state != "over" or game.winner is None or not watcher.fair["verified"]
                    or any(c.fair["failed"] for c in [watcher] + [b.net for b in room.bots])):
                raise RuntimeError("invalid result or dice verification failed")
        finally:
            if "watcher" in locals():
                watcher.close()
            room.close()
            net_client.SESSION_DIR = old


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    run()
