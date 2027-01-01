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
	python -m benchmarks.run_effect_benchmark --runs 100 --seed 17
