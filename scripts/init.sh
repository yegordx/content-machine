#!/bin/sh
# First start (and safe to repeat): models, database schema, knowledge, the character card, starting radar phrases.
set -e
python scripts/get_models.py
python -m core check
python -m core init
python -m researcher seed
echo "init done — now: docker compose up -d"
