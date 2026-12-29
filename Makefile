PYTHON ?= python
.PHONY: run test check smoke replay drill restart portable

run:
	$(PYTHON) -m uvicorn app:app --host 127.0.0.1 --port 8031

test:
	$(PYTHON) -m unittest discover -s tests -t . -v

check:
	$(PYTHON) -m scripts.check --browser

smoke:
	$(PYTHON) smoke.py

replay:
	$(PYTHON) -m scripts.replay

portable:
	$(PYTHON) -m scripts.portable

drill:
	$(PYTHON) -m scripts.drill

restart:
	$(PYTHON) -m scripts.restart
