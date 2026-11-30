import copy

from app.config import DEFAULTS
from app.main import _scan_interval_seconds


def test_scan_interval_seconds():
    cfg = copy.deepcopy(DEFAULTS)
    assert _scan_interval_seconds(cfg) == 3600

    cfg["scan"]["interval_minutes"] = 15
    assert _scan_interval_seconds(cfg) == 900

    cfg["scan"]["interval_minutes"] = 0
    assert _scan_interval_seconds(cfg) == 60
