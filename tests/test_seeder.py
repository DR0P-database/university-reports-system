from __future__ import annotations

import importlib.util
import sys
from datetime import date
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]


def _load_seeder():
    spec = importlib.util.spec_from_file_location(
        "unified_seeder", ROOT / "tools/data-seeder/seeder.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["unified_seeder"] = module
    spec.loader.exec_module(module)
    return module


def test_seed_config_defaults_match_reference_dataset() -> None:
    seeder = _load_seeder()
    cfg = seeder.SeedConfig(
        student_count=1000,
        university_count=2,
        group_size=30,
        week_count=4,
        start_date=date(2026, 9, 7),
    )
    assert cfg.expected_group_count == 34
    assert cfg.expected_schedule_count == 408
    assert cfg.expected_attendance_count == 4000
    assert cfg.expected_graph_node_count == 1464
    assert cfg.expected_graph_relationship_count == 1496


def test_deterministic_ids_tags_and_materials() -> None:
    seeder = _load_seeder()
    assert seeder.deterministic_id("same-key") == seeder.deterministic_id("same-key")
    assert seeder.lecture_tags(1) == ["специальная-дисциплина"]
    assert seeder.lecture_tags(2) == ["специальная-дисциплина"]
    assert seeder.lecture_tags(3) == ["общая-дисциплина"]
    assert seeder.lecture_requirements(1) is not None
    assert seeder.lecture_requirements(4) is not None
    assert seeder.lecture_requirements(2) is None

    mats = seeder.lecture_material_payloads(uuid4(), "Курс 1, занятие 2", "lecture", 2, 90)
    assert len(mats) == 2
    assert "нормализация" in mats[0]["content_text"].lower()
    assert mats[0]["metadata"]["material_number"] == 1
    assert mats[1]["metadata"]["material_number"] == 2
