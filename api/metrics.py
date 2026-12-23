"""Prometheus metrics endpoint — reserved slot, filled by issue #10.

Registered in api/index.py by the foundation issue (#2) so #10 only edits
this file. It deliberately exposes no routes until then.
"""
from __future__ import annotations

from fastapi import APIRouter

router = APIRouter()
