"""Vercel Python serverless entrypoint routing all /api/* requests."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app import DATA_PATH, TollAppHandler  # noqa: E402
from toll_engine import TollDataset  # noqa: E402

_DATASET = TollDataset(DATA_PATH)


class handler(TollAppHandler):  # noqa: N801 - Vercel requires lowercase `handler`
    dataset = _DATASET
