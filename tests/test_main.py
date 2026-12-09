import copy

from app.config import DEFAULTS
from app.main import _scan_interval_seconds, build_parser


def test_subtitle_debug_parser():
    args = build_parser().parse_args(["subtitle-debug", "--rating-key", "407023"])
    assert args.command == "subtitle-debug"
    assert args.rating_key == "407023"


def test_scan_interval_seconds():
    cfg = copy.deepcopy(DEFAULTS)
    assert _scan_interval_seconds(cfg) == 3600

    cfg["scan"]["interval_minutes"] = 15
    assert _scan_interval_seconds(cfg) == 900

    cfg["scan"]["interval_minutes"] = 0
    assert _scan_interval_seconds(cfg) == 60
