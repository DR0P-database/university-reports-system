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


def test_deterministic_ids_and_materials() -> None:
    seeder = _load_seeder()
    assert seeder.deterministic_id("same-key") == seeder.deterministic_id("same-key")
    assert seeder.lecture_requirements(1) is not None
    assert seeder.lecture_requirements(4) is not None
    assert seeder.lecture_requirements(2) is None

    mats = seeder.lecture_material_payloads(uuid4(), "Курс 1, занятие 2", "lecture", 2, 90)
    assert len(mats) == 2
    assert "нормализация" in mats[0]["content_text"].lower()
    assert mats[0]["metadata"]["material_number"] == 1
    assert mats[1]["metadata"]["material_number"] == 2


def test_mirea_email_and_group_prefixes() -> None:
    seeder = _load_seeder()
    assert seeder.GROUP_PREFIXES == ("БСБО", "БАСО", "БИСО", "ББПО")
    counts: dict[str, int] = {}
    assert (
        seeder.build_student_email("Иванов", "Александр", "Иванович", counts)
        == "ivanov.a.i@edu.mirea.ru"
    )
    assert (
        seeder.build_student_email("Иванов", "Анна", "Иванович", counts)
        == "ivanov.a.i2@edu.mirea.ru"
    )


def test_dmy_date_format_and_no_fallback_in_openapi() -> None:
    import pytest
    from shared.http_common import format_date, parse_dmy_date

    assert parse_dmy_date("01-09-2026") == date(2026, 9, 1)
    assert format_date(date(2026, 9, 1)) == "01-09-2026"
    with pytest.raises(ValueError):
        parse_dmy_date("2026-09-01")

    service_paths = [
        ("report_svc_openapi", ROOT / "services/report-service/app/main.py"),
        ("room_svc_openapi", ROOT / "services/room-report-service/app/main.py"),
        ("group_svc_openapi", ROOT / "services/group-hours-report-service/app/main.py"),
    ]
    for mod_name, path in service_paths:
        svc_dir = str(path.parents[1])
        if svc_dir in sys.path:
            sys.path.remove(svc_dir)
        sys.path.insert(0, svc_dir)
        for name in list(sys.modules):
            if name == "app" or name.startswith("app."):
                del sys.modules[name]
        spec = importlib.util.spec_from_file_location("app.main", path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        sys.modules["app.main"] = mod
        spec.loader.exec_module(mod)
        schema = mod.app.openapi()
        for tag in schema.get("tags", []):
            assert "fallback" not in tag.get("description", "").lower()
        for methods in schema.get("paths", {}).values():
            for op in methods.values():
                assert "fallback" not in op.get("summary", "").lower()
                assert "fallback" not in op.get("description", "").lower()
