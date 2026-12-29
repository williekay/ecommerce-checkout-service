.PHONY: test demo serve seed docker-build docker-run clean
test:
	PYTHONPATH=src python3 -m unittest discover -s tests -v
demo:
	python3 scripts/demo.py
serve:
	PYTHONPATH=src python3 -m ecommerce_checkout_service serve
seed:
	PYTHONPATH=src python3 -m ecommerce_checkout_service seed
docker-build:
	docker build -t ecommerce-checkout-service .
docker-run:
	docker compose up --build
clean:
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
