"""Stability pins (ADR-0029 §5, plan v1.0 §2.1, M67).

Each pin is a committed JSON table under ``tables/`` and a collector that
rebuilds it from the code. ``test_pins.py`` fails when they differ, so a
change to the covered surface needs a reviewed table update:

    uv run python -m tests.stability --write
"""
