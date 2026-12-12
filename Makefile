.PHONY: help brain-sync brain-init test agent-build agent-run brain-run mcp

help:
	@echo "Ambient — dev tasks"
	@echo "  make brain-sync    # uv sync the Python brain"
	@echo "  make brain-init    # initialise the local store"
	@echo "  make test          # run brain tests"
	@echo "  make agent-build   # build the Swift capture agent"
	@echo "  make agent-run     # run the Swift agent (foreground)"
	@echo "  make brain-run     # run the brain service loop (M2+)"
	@echo "  make mcp           # run the FastMCP stdio server (M5+)"

brain-sync:
	cd brain && uv sync

brain-init:
	cd brain && uv run ambient brain --init

test:
	cd brain && uv run pytest -q

agent-build:
	cd agent && swift build

agent-run:
	cd agent && swift run AmbientAgent

brain-run:
	cd brain && uv run ambient brain

mcp:
	cd brain && uv run ambient mcp

sign-setup:
	bash deploy/setup-signing.sh

install-agents:
	bash deploy/install-launchagents.sh

uninstall-agents:
	bash deploy/uninstall-launchagents.sh

ollama-setup:
	bash deploy/setup-ollama.sh

encrypt-setup:
	bash deploy/setup-sqlcipher.sh

finetune:
	bash train/run.sh

remote-mcp:
	bash deploy/setup-remote-mcp.sh

connect-calendars:
	bash deploy/connect-calendars.sh

connect-dashboard:
	bash deploy/connect-dashboard.sh

dashboard-dev:
	cd dashboard && DATA_DIR=/tmp/ambient-dash INGEST_TOKEN=dev \
	  uv run --with fastapi --with uvicorn --with jinja2 uvicorn app.main:app --port 8099

status:
	cd brain && uv run ambient status
