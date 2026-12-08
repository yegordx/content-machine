#!/bin/sh
# First start (and safe to repeat): models, database schema, knowledge, the character card, starting radar phrases.
#   sh scripts/init.sh           everything (~3 GB of models)
#   sh scripts/init.sh --small   only the small models (~30 MB): enough for the demo and the tests
set -e
python scripts/get_models.py "$@"
python -m core check
python -m core init
python -m researcher seed
echo "init done — now: docker compose up -d"
