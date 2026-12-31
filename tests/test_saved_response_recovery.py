import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "prod"))

from dry_sys.store import DiaryStore, RevisionConflictError


def test_concurrent_state_writes_use_separate_temporary_files(tmp_path):
    store = DiaryStore(tmp_path)
    store.open_clasp_from_ui()
    errors = []

    def work(i):
        for _ in range(60):
            try:
                if i % 2:
                    store.touch_activity()
                else:
                    store.set_editing(True, "night:test")
            except Exception as e:
                errors.append(e)

    threads = [threading.Thread(target=work, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors, errors
    assert not list(tmp_path.rglob("*.tmp"))
