# Loaded automatically by gunicorn from the working directory.
# /sync can take several minutes (inventory activations + batched writes),
# so the default 30 s worker timeout is far too short.
timeout = 900
graceful_timeout = 60
