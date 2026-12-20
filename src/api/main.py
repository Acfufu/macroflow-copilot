"""Uvicorn local entry point for MacroFlow Copilot FastAPI backend."""

from __future__ import annotations

import os

import uvicorn


def main() -> None:
    host = os.getenv("MACROFLOW_API_HOST", "127.0.0.1")
    port = int(os.getenv("MACROFLOW_API_PORT", "8000"))
    uvicorn.run("src.api.app:app", host=host, port=port, reload=False)


if __name__ == "__main__":
    main()
