"""`python -m api`: serve on loopback only, since the app has no auth."""

import uvicorn

from core.config import get_settings

if __name__ == "__main__":
    uvicorn.run("api.main:app", host="127.0.0.1", port=get_settings().api_port)
