"""No app code writes or reads a sync marker any more.

Synced readings find their owner by foreign key, so the old
``[AUTO-SYNC from <kind> #<id>]`` note is just text. Only migrations (which
moved the markers onto the columns) and the import's strip (which cuts them out
of old export files) still spell it.
"""

from pathlib import Path

_APP = Path(__file__).resolve().parents[2] / "app"
_ALLOWED = (_APP / "migrations", _APP / "routes" / "import_data" / "_marker_strip.py")


def test_only_migrations_and_the_import_strip_spell_the_marker() -> None:
    files = sorted(_APP.rglob("*.py"))
    assert len(files) > 100, _APP
    spelled = [
        path.relative_to(_APP).as_posix()
        for path in files
        if "[AUTO-SYNC" in path.read_text(encoding="utf-8")
        and not any(path.is_relative_to(root) for root in _ALLOWED)
    ]
    assert spelled == []
