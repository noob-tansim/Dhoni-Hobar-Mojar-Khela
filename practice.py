"""In-process classmates for a local match. All traffic still crosses TCP."""
import logging
import threading
from types import SimpleNamespace

from client_console import ConsoleClient
from common import make_logger
from server import Server


class BotLog(logging.LoggerAdapter):
    def process(self, msg, kwargs):
        return f"[bot {self.extra['name']}] {msg}", kwargs


class SilentBot(ConsoleClient):
    def out(self, text=""):
        # Suppress the interactive narration. Network events still go to the log.
        pass


class LocalRoom:
    def __init__(self, rounds=10, players=3, delay=1.65, log=None):
        self.log = log or make_logger("DEMO")
        args = SimpleNamespace(host="127.0.0.1", port=0, name="পদ্মা", cash=None, max_rounds=rounds,
                               max_conns=8, turn_timeout=90, no_discovery=True, auction_seconds=12)
        self.server = Server(args, self.log)
        self.players, self.delay = players, delay
        # A GUI can hold the next bot decision until the local roll has landed.
        self.presentation_ready = threading.Event()
        self.presentation_ready.set()
        self.bots = []
        self.worker = threading.Thread(target=self.server.serve_forever, daemon=True, name="local-server")

    def start(self):
        self.worker.start()
        if not self.server.listening.wait(4):
            raise RuntimeError("Could not start the local server")
        self.port = self.server.args.port
        return self.port

    def add_bot(self, name):
        args = SimpleNamespace(host="127.0.0.1", port=self.port, name=name, lang="bn", bot=True,
                               spectate=False, autostart=self.players, password=None,
                               bot_delay=self.delay, exit_on_end=True, presentation_ready=self.presentation_ready)
        bot = SilentBot(args, BotLog(self.log, {"name": name}))
        self.bots.append(bot)
        threading.Thread(target=bot.run, daemon=True, name=f"bot-{name}").start()
        return bot

    def close(self):
        for bot in self.bots:
            bot.net.closing = True  # the local server is going away, so never retry this seat
            bot.stop()
        self.presentation_ready.set()
        self.server.stop()
        if self.worker.is_alive():
            self.worker.join(timeout=2)
