.PHONY: test demo api worker benchmark
test:
	python -m unittest discover -s tests -v
demo:
	python scripts/demo.py
api:
	python -m agentkernel
worker:
	python -m agentkernel.worker
benchmark:
	python -m benchmarks.local --runs 100 --workers 4
