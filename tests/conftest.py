"""Let a bare `uv run pytest` at the repository root collect cleanly.

Two suites need packages that are not in the uv environment. CI runs each one in its own
Python 3.11 environment that has them (.github/workflows/ci.yml):
  - tests/test_api.py      : fastapi and httpx (FastAPI's TestClient), the API's pins
  - tests/assistant/       : the route assistant's pins (assistant/requirements*.txt)
Without those packages their imports fail at collection, so here we skip collecting a
suite only when one of its packages is missing. Where they are installed (as in CI)
nothing is skipped. Standard library only, so this loads in every environment.
"""

import importlib.util


def _installed(module: str) -> bool:
    """True if `module` can be imported. find_spec raises, rather than returning None,
    when a parent package is missing (google.genai without google), hence the try."""
    try:
        return importlib.util.find_spec(module) is not None
    except ModuleNotFoundError:
        return False


# Paths are relative to this tests/ directory.
collect_ignore_glob = []
if not all(_installed(m) for m in ("fastapi", "httpx")):
    collect_ignore_glob.append("test_api.py")
if not all(_installed(m) for m in ("fastapi", "httpx", "respx", "google.genai")):
    collect_ignore_glob.append("assistant/*")
