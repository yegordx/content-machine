# Shortcuts for docker compose. Without make (e.g. on Windows) run the commands on the right by hand.
DC = docker compose
CLI = $(DC) run --rm cli

.PHONY: build init up down ps logs status test demo check reset

build:      ## build the image
	$(DC) build

init:       ## models, migrations, knowledge, the character (safe to repeat)
	$(CLI) sh scripts/init.sh

up:         ## start the machine
	$(DC) up -d

down:       ## stop the machine (data stays)
	$(DC) down

ps:         ## health of every part
	$(DC) ps

logs:       ## follow the logs (make logs s=producer — one part)
	$(DC) logs -f --tail 100 $(s)

status:     ## heartbeats, queues, today's spending
	$(CLI) python -m core status

check:      ## validate knowledge/ after you edit it
	$(CLI) python -m core check

test:       ## the full test suite (fake providers, a separate test database)
	$(CLI) python -m pytest -q

demo:       ## the pipeline on fakes, no keys: idea card → 👍 → job; prints the Telegram messages
	$(CLI) python -m pytest -q -s tests/test_demo.py

reset:      ## DANGER: stop and delete the database volume
	$(DC) down -v
