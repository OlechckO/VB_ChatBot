#!/bin/sh
# Start the bot using the project's own Python 3.13 environment.
# Usage:  ./run.sh          (from the volleybot folder)
cd "$(dirname "$0")" || exit 1
exec .venv/bin/python bot.py
