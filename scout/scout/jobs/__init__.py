"""Worker base (work package W-01, proposal-data-first.md section 1.5).

- queue.py: the Procrastinate app with the queues "default" and "interactive".
- tasks.py: the connector run task and the reprocess task.
- kinds.py: the map from jobs.schedule.kind to a task.
- scheduler.py: starts the due rows of jobs.schedule.
- heartbeat.py: one jobs.worker_heartbeat row each minute.
- recovery.py: ends interrupted runs and stalled queue jobs.
- agents_fire.py: the agent job queue and the /fire client of the cloud agents (AG-6).
- runtime.py: the worker process (python -m scout.worker).
- health.py: the container health check (python -m scout.jobs.health).
"""
