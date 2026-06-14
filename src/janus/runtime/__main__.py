"""Run the Janus runtime: ``python -m janus.runtime``."""

import os

import uvicorn


def main() -> int:
    uvicorn.run(
        "janus.runtime.main:app",
        host=os.getenv("AGENT_RUNTIME_HOST", "127.0.0.1"),
        port=int(os.getenv("AGENT_RUNTIME_PORT", "8787")),
        access_log=False,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
