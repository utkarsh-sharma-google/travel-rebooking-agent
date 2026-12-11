.PHONY: install test eval lint adk-web adk-eval tf-validate

install:
	python3 -m pip install -e ".[dev]"

test:
	pytest -v

eval:
	python3 -m evals.run_evals

lint:
	ruff check src tests evals

# Official Google ADK CLI developer commands (requires configured .env or Vertex AI ADC)
adk-web:
	adk web src

adk-eval:
	adk eval src/travel_rebooking_agent evals/travel_rebooking.evalset.json

tf-validate:
	cd infra/terraform && terraform fmt -check && terraform init -backend=false && terraform validate
