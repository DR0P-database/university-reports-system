from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Ensure gateway auth settings validate cleanly during tests.
os.environ.setdefault("JWT_SECRET", "test-secret-key-with-at-least-32-characters!!")
os.environ.setdefault("REDIS_ENABLED", "true")
