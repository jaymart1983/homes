"""The Procrastinate app of Scout (proposal-data-first.md section 2.1, PLAN.md section 3.1).

Queues:
- "default": long jobs, for example a listing refresh, an Overture load or a reprocess.
- "interactive": short jobs that a person waits for, for example a listing report.
  The worker keeps one slot for this queue only. A long job never uses that slot.

The Procrastinate tables are in the schema jobs (scout/db/migrations/0011_p0_03_procrastinate.sql).
The roles scout_app and scout_worker find them through their search_path "public, jobs".
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

import procrastinate

from scout.ingest.connector import QUEUE_DEFAULT, QUEUE_INTERACTIVE

QUEUES = (QUEUE_DEFAULT, QUEUE_INTERACTIVE)
# Namespace of the Scout tasks. A task name is "scout:<name>".
NAMESPACE = "scout"


BlueprintFactory = Callable[[], procrastinate.Blueprint]


def make_app(conninfo: str, *, blueprints: Iterable[BlueprintFactory] = ()) -> procrastinate.App:
    """Return a Procrastinate app on the database of conninfo with the Scout tasks.

    Tests add their own tasks with extra blueprint factories.
    Each extra blueprint gets the namespace "test<n>".
    A factory returns a new blueprint each time, because App.add_tasks_from() changes the blueprint.
    """
    from scout.jobs.mail import build_blueprint as build_mail_blueprint
    from scout.jobs.tasks import build_blueprint

    app = procrastinate.App(
        connector=procrastinate.PsycopgConnector(
            conninfo=conninfo,
            min_size=2,
            max_size=8,
            kwargs={"application_name": "scout-worker-queue"},
        ),
    )
    app.add_tasks_from(build_blueprint(), namespace=NAMESPACE)
    # Work package M3: the mail ingest task on the queue "mail".
    app.add_tasks_from(build_mail_blueprint(), namespace=NAMESPACE)
    for n, factory in enumerate(blueprints):
        app.add_tasks_from(factory(), namespace=f"test{n}")
    return app
