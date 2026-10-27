"""Postgres memory in compose: the factory 128MB shared_buffers must not come back silently (pg-tuning, 22.10)."""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = ROOT / "deploy/docker-compose.yml"

PG_COMMAND = [
    "postgres",
    "-c",
    "shared_buffers=1GB",
    "-c",
    "effective_cache_size=3GB",
    "-c",
    "work_mem=16MB",
    "-c",
    "maintenance_work_mem=256MB",
    "-c",
    "random_page_cost=1.1",
]


def _postgres_service() -> dict:
    return yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]["postgres"]


def test_postgres_command_carries_memory_tuning():
    assert _postgres_service()["command"] == PG_COMMAND


def test_postgres_shm_size_is_512mb():
    # Docker gives /dev/shm 64MB by default - parallel PG queries run into it.
    assert _postgres_service()["shm_size"] == "512mb"
