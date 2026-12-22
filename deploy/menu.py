"""Preview the Telegram command menu locally. Use --apply only after review."""

import argparse

from src.telegram import client

COMMANDS = {
    "start": "Welcome and setup",
    "home": "Open your dashboard",
    "calendar": "Manage optional Google Calendar sync",
    "export": "Download a confirmed schedule by ID (.ics)",
    "add": "Open a session in Google Calendar by ID",
    "today": "See today's plan",
    "week": "Review the week",
    "tasks": "List open tasks",
    "focus": "Check your timer",
    "access": "Check assistant access",
    "settings": "View preferences",
    "privacy": "Manage saved data and connections",
    "delete": "Review account deletion",
    "help": "Browse all commands",
}


def publish():
    current = client.api("getMyCommands")
    menu = {item["command"]: item["description"] for item in current}
    menu.update(COMMANDS)
    menu.pop("code", None)
    commands = [{"command": k, "description": v} for k, v in menu.items()]
    if commands != current:
        client.api("setMyCommands", commands=commands)
    if client.api("getMyCommands") != commands:
        raise SystemExit("Could not verify the default command menu.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    if parser.parse_args().apply:
        publish()
    else:
        for command, description in COMMANDS.items():
            print(f"/{command} - {description}")
