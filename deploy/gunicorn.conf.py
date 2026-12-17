"""Keep the worker heartbeat independent of long, blocking HTTP transfers."""

worker_class = 'gthread'
threads = 4
timeout = 600
