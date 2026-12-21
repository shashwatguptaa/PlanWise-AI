"""Single Telegram consumer. Run with python -m deploy.poller."""

import signal
import threading

import main  # noqa: F401  Register the same SQLAlchemy models as the API.
from src.telegram import bot, client


def run():
    if not all(client.config()):
        raise SystemExit(
            "Set TELEGRAM_TOKEN and TELEGRAM_USERNAME before enabling polling."
        )
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    bot.poll(stop)


if __name__ == "__main__":
    run()
