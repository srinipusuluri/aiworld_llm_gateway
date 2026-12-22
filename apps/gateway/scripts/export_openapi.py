"""Write docs/openapi.json from the app. Usage: python scripts/export_openapi.py [out_path]."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gateway.config import Settings  # noqa: E402
from gateway.main import create_app  # noqa: E402


def build_schema() -> dict:
    settings = Settings(_env_file=None, ENVIRONMENT="test", API_KEY_PEPPER="export",
                        JWT_SECRET="export-secret-0123456789abcdef0123456789",
                        DATABASE_URL="sqlite+aiosqlite:///:memory:")
    app = create_app(settings)  # no I/O: state is built lazily on first request
    return app.openapi()


def main() -> None:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT.parent.parent / "docs" / "openapi.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(build_schema(), indent=2, sort_keys=True) + "\n")
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
