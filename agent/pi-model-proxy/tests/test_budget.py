from concurrent.futures import ThreadPoolExecutor
import json
from budget import Budget


def test_reservations_are_atomic_and_durable(tmp_path):
    path = tmp_path / "usage.json"
    def reserve(_):
        return Budget(path, 100, 10).reserve(20, 40)
    with ThreadPoolExecutor(8) as pool:
        reservations = [r for r in pool.map(reserve, range(8)) if r]
    assert sorted(r[1] for r in reservations) == [40, 60]
    assert json.loads(path.read_text())["requests"] == 2
    b = Budget(path, 100, 10)
    for reservation in reservations:
        b.settle(reservation, 5)
    assert json.loads(path.read_text())["tokens"] == 10


def test_settlement_stays_on_original_date(tmp_path, monkeypatch):
    path = tmp_path / "usage.json"
    b = Budget(path, 200, 1)
    old = b.reserve(10, 40)
    assert b.reserve(10, 40) is None
    monkeypatch.setattr("budget._today", lambda: "2100-01-01")
    assert b.reserve(20, 80)
    b.settle(old, 15)
    assert json.loads(path.read_text()) == {"date": "2100-01-01", "tokens": 100, "requests": 1}
