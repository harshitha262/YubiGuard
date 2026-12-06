.PHONY: run up down test bench quality sample logs
# ONE COMMAND: build everything, start services, run the sample evaluation, leave the stack running.
run:
	docker compose up --build -d db api worker
	docker compose run --rm --build sample
	@echo "\nAPI docs: http://localhost:8000/docs   Dashboard: http://localhost:8000/  (demo key: demo-reader-key)"

up:
	docker compose up --build

down:
	docker compose down -v

# Full test suite in Docker: builds the `test` image stage and starts PostgreSQL.
test:
	docker compose --profile test run --rm --build tests

quality:
	python benchmarks/eval_quality.py --set B --seed 777 --tag v2_heldout_B

bench:
	python benchmarks/bench_perf.py
