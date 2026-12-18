"""`python -m app` starts the service on port 8000."""

import os

import uvicorn

port = int(os.environ.get("PORT", 8000))
print(
    f"Open UI: http://127.0.0.1:{port}/  |  Swagger Docs: http://127.0.0.1:{port}/docs", flush=True
)
uvicorn.run("app.main:app", host="0.0.0.0", port=port)
