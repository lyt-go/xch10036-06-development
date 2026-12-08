.PHONY: install backend frontend test-backend scenario typecheck-frontend build-frontend

install:
	cd backend && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
	cd frontend && npm ci

backend:
	cd backend && ./run.sh

frontend:
	cd frontend && npm run dev

test-backend:
	cd backend && .venv/bin/python -m pytest tests/ -q

# W-3 同点 21℃→18℃ 更正冲突全链路场景重演（63 项断言，退出码非 0 即失败）
scenario:
	cd backend && .venv/bin/python scripts/run_compensation_scenario.py

typecheck-frontend:
	cd frontend && npm run typecheck

build-frontend:
	cd frontend && npm run build
