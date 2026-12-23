import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))


@pytest.fixture(autouse=True)
def private_var(tmp_path, monkeypatch):
    """No test may touch the real databases or the real trial log."""
    import gauntlet.report.backup  # noqa: F401  (loads every module that holds a path)
    from gauntlet import config

    for name in ("MARKET_DB", "PAPER_DB", "LEDGER", "LIVE_DIR", "STATUS_DIR", "REPORTS_DIR", "VAULT_DB"):
        relative = getattr(config, name).relative_to(config.VAR)
        for module in list(sys.modules.values()):
            if getattr(module, "__name__", "").startswith("gauntlet") and hasattr(module, name):
                monkeypatch.setattr(module, name, tmp_path / relative)
    monkeypatch.setattr("gauntlet.report.backup.FOLDER", tmp_path / "backup")
    monkeypatch.setattr("gauntlet.data.client.VAR", tmp_path)
    return tmp_path
