# Local stack (brief section 10, ADR 0030). Everything runs on 127.0.0.1; state lives in .data/.
# Offline:  KESTREL_LLM_PROVIDER=fake KESTREL_RETRIEVAL_MODELS=fake make up
# Reset:    make reset              (lists what it deletes, then asks)
#           make reset ARGS=--yes   (no prompt; add --delete-env to delete .env too)

.PHONY: up down reset status

up:
	uv run python scripts/dev.py up

down:
	uv run python scripts/dev.py down $(ARGS)

reset:
	uv run python scripts/dev.py reset $(ARGS)

status:
	uv run python scripts/dev.py status
