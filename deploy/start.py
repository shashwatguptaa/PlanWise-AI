"""Build and start the local Compose deployment from the project root."""

import argparse
import subprocess
import sys
from pathlib import Path

from deploy.check import check


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--telegram",
        action="store_true",
        help="Enable the single Telegram poller after configuring the bot",
    )
    args = parser.parse_args()
    if not Path(".env.production").exists():
        subprocess.run([sys.executable, "deploy/init.py"], check=True)
    compose = [
        "docker",
        "compose",
        "--env-file",
        ".env.production",
        "-f",
        "compose.deploy.yml",
    ]
    if args.telegram:
        compose.extend(["--profile", "telegram"])
    subprocess.run([*compose, "config", "--quiet"], check=True)
    subprocess.run([*compose, "build", "migrate"], check=True)
    subprocess.run([*compose, "up", "-d"], check=True)
    check()


if __name__ == "__main__":
    main()
