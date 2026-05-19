.PHONY: kronos-regression kronos-regression-512 kronos-regression-256

PYTHON := ./backend/.venv/bin/python
KRONOS_CHECK := backend/kronos_regression_check.py

kronos-regression:
	@echo "Running Kronos regression check (512 + 256)..."
	@$(PYTHON) $(KRONOS_CHECK) --context-len 512
	@$(PYTHON) $(KRONOS_CHECK) --context-len 256

kronos-regression-512:
	@$(PYTHON) $(KRONOS_CHECK) --context-len 512

kronos-regression-256:
	@$(PYTHON) $(KRONOS_CHECK) --context-len 256
