"""Worker entry point: python -m scout.worker (compose service "worker", PLAN.md section 3.1)."""

from scout.jobs.runtime import main

if __name__ == "__main__":
    raise SystemExit(main())
