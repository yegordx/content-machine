# Shortcuts for docker compose. Without make (e.g. on Windows) run the commands on the right by hand.
DC = docker compose
CLI = $(DC) run --rm cli

.PHONY: build init up down ps logs status test demo check reset

build:      ## build the image
	$(DC) build

init:       ## models, migrations, knowledge, the character (safe to repeat); make init small=1 — ~30 MB of models
	$(CLI) sh scripts/init.sh $(if $(small),--small)

up:         ## check knowledge/ and .env keys, then start the machine
	$(CLI) python -m core check
	$(DC) up -d

down:       ## stop the machine (data stays)
	$(DC) down

ps:         ## health of every part
	$(DC) ps

logs:       ## follow the logs (make logs s=producer — one part)
	$(DC) logs -f --tail 100 $(s)

status:     ## heartbeats, queues, today's spending
	$(CLI) python -m core status

check:      ## validate knowledge/ and show which .env keys are set
	$(CLI) python -m core check

test:       ## the full test suite (fake providers, a separate test database)
	$(CLI) python -m pytest -q

demo:       ## the repeat path on fakes, no keys: library video → frame card → video card → final; prints the cards
	$(CLI) python -m pytest -q -s tests/test_demo.py

reset:      ## DANGER: stop and delete the database volume
	$(DC) down -v
