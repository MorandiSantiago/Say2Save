import re
from pathlib import Path


def test_window_accepts_console_message_and_legacy_loopback_only():
    root = Path(__file__).resolve().parents[2]
    cli = (root / "src/local_meeting_ai/cli.py").read_text(encoding="utf-8")
    window = (root / "scripts/windows_pilot/Window.cs").read_text(encoding="utf-8")
    pattern = re.search(r'Regex.Match\(e.Data, @"([^"]+)"', window)[1]
    url = "http://127.0.0.1:8765"
    assert 'print(f"Say2Save is starting at {url}", flush=True)' in cli
    for name in ("Say2Save", "Meet2Notes"):
        assert re.fullmatch(pattern, f"{name} is starting at {url}")[1] == url
    assert not re.fullmatch(pattern, "Say2Save is starting at http://example.org:8765")
