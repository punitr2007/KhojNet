"""saarthi privacy gate: no secret/PII log leaks in src/, and .gitignore covers secrets."""

import pytest

from khojnet import config

saarthi_cfg = pytest.importorskip("saarthi.config")
from saarthi.guards.privacy_guard import check_privacy_and_logs  # noqa: E402

INDIAN_PII = {"aadhaar", "pan", "dl_number", "psv_badge", "phone", "address"}


def test_privacy_gate():
    root = config.ROOT
    changed = [p.relative_to(root).as_posix() for p in (root / "src").rglob("*.py")]
    security = saarthi_cfg.SecurityConfig(
        sensitive_fields=sorted(set(saarthi_cfg.SecurityConfig().sensitive_fields) | INDIAN_PII))
    assert check_privacy_and_logs(root, changed, security) is None


def test_log_redactor():
    import logging

    config._install_redactor()
    h = logging.getLogger("khojnet").handlers[0]
    rec = logging.LogRecord("khojnet", logging.INFO, "", 0, "aadhaar 1234 5678 9012 pan ABCDE1234F key sgai-0123456789abcdef0123", None, None)
    out = h.format(rec)
    assert "1234 5678 9012" not in out and "ABCDE1234F" not in out and "sgai-0123" not in out
