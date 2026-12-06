# Uses the local virtualenv (.venv) if present; otherwise the Python/dbt on PATH.
BIN := $(if $(wildcard .venv/bin/python),$(CURDIR)/.venv/bin/,)
PY  := $(BIN)python
DBT := $(BIN)dbt

.PHONY: setup ingest dbt-deps dbt-build app all clean

setup:            ## Create .venv and install dependencies
	python3 -m venv .venv && .venv/bin/pip install -r requirements.txt

ingest:           ## Generate 365 synthetic days and load them into raw (DuckDB)
	$(PY) ingestion/generate_and_load_pharma.py

dbt-deps:         ## Install dbt_utils and dbt_expectations
	cd dbt_pharma && $(DBT) deps

dbt-build:        ## Seeds + models + tests
	cd dbt_pharma && $(DBT) deps && $(DBT) build

app:              ## Launch the Streamlit app
	$(BIN)streamlit run app/app_counter.py

all: ingest dbt-build   ## Full pipeline (then: make app)

clean:            ## Delete the warehouse and dbt artifacts
	rm -rf data/*.duckdb data/*.duckdb.wal dbt_pharma/target dbt_pharma/dbt_packages dbt_pharma/logs
