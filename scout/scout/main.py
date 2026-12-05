"""ASGI entry point: uvicorn scout.main:app.

The app reads its settings at start. It refuses to start without the session key, the secret store
key and the database passwords (scout.api.config). Keep the health route: the image health check calls it.
"""

from scout.api.app import create_app

app = create_app()
