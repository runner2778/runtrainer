"""今日建议缓存键：加练请求/附言各自成键，不能被早上那份缓存吞掉。"""
from __future__ import annotations

from runtrainer.db.repos import kv_repo
from runtrainer.services import coach_service
from runtrainer.utils import jsonutil


def test_advice_keys_are_distinct_per_request_shape():
    base = coach_service._advice_key("2026-10-20")
    extra = coach_service._advice_key("2026-10-20", True)
    noted = coach_service._advice_key("2026-10-20", False, "今天想加练")
    assert base == "coach:2026-10-20"
    assert len({base, extra, noted}) == 3


def test_load_advice_prefers_the_latest_variant():
    extra = coach_service._advice_key("2026-10-20", True)
    kv_repo.set_app_state("coach:2026-10-20", jsonutil.dumps({"summary": "早上那份"}))
    kv_repo.set_app_state(extra, jsonutil.dumps({"summary": "加练版"}))
    kv_repo.set_app_state("coach:2026-10-20:latest", extra)
    assert coach_service.load_advice("2026-10-20")["summary"] == "加练版"


def test_load_advice_falls_back_to_base_key_without_pointer():
    kv_repo.set_app_state("coach:2026-10-20", jsonutil.dumps({"summary": "旧库"}))
    assert coach_service.load_advice("2026-10-20")["summary"] == "旧库"


def test_load_advice_none_when_empty():
    assert coach_service.load_advice("2026-10-21") is None
