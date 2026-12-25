from __future__ import annotations

from django.apps import AppConfig


class BenchConfig(AppConfig):
    """Minimal Django AppConfig for benchmark domain models."""

    name = "bench_app"
    label = "bench"
