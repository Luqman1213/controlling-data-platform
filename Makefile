PY ?= python
export PYTHONPATH := src

.PHONY: data close all model test lint clean

data:        ## regenerate synthetic source extracts (Jan-Nov 2026)
	$(PY) -m ctrlplatform.generate --last-period 2026-11

close:       ## monthly close for one period, e.g. make close PERIOD=2026-11
	$(PY) -m ctrlplatform.pipeline close --period $(PERIOD)

all:         ## load all periods and run the close for the last one
	$(PY) -m ctrlplatform.pipeline run-all --last-period 2026-11

model:       ## regenerate the Power BI semantic model (TMDL)
	$(PY) scripts/build_powerbi_model.py

test:
	$(PY) -m pytest -q

lint:
	ruff check .

clean:
	rm -f data/warehouse.sqlite*
