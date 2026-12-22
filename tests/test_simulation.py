import pytest

pytest.importorskip("mcp")
from simulation import simulate  # noqa: E402


def test_two_months_of_work_ties_out(tmp_path, monkeypatch):
    monkeypatch.setenv("BOOKS_DB", str(tmp_path / "books.db"))
    monkeypatch.setenv("BOOKS_HOSTS", "testserver")
    result = simulate(tmp_path)
    assert result["findings"] == []
    assert set(result["net_income"]) == {"2026-10", "2026-11"}
