"""Executed by the isolated wrapper, outside of site-packages."""

import sys
from pathlib import Path

root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root / "lib"))
from agent_relay.cli import main  # noqa: E402

raise SystemExit(main(root))
