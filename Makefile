# The package lives under src/, so src must be on PYTHONPATH. Setting it here
# means `make run` and `make test` work from a clean checkout with no install step.
export PYTHONPATH := src

.PHONY: help install run test clean

help:
	@echo "make install   install python dependencies"
	@echo "make run       run the full extraction -> curation -> scoring pipeline"
	@echo "make test      run the test suite"
	@echo "make clean     remove generated curated data and outputs"

install:
	pip install -r requirements.txt

run:
	python -m ifta.pipeline --config config/config.yaml

test:
	pytest tests

clean:
	rm -rf data/curated/*.parquet data/quarantine/* outputs/*.csv outputs/*.json outputs/pipeline.log
