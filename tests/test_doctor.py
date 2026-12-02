from app.doctor import run_checks


def test_required_offline_checks_pass():
    failed = [c for c in run_checks(online=False) if c.required and not c.ok]
    assert not failed, failed
