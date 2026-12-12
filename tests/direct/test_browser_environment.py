from llmstack.direct.verify_browser import _launch_options


def test_container_system_chromium_keeps_sandbox(monkeypatch):
    monkeypatch.setenv('PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH', '/usr/bin/chromium')
    assert _launch_options(None)['executable_path'] == '/usr/bin/chromium'
    assert _launch_options(None)['chromium_sandbox'] is True
    assert _launch_options('/custom/chrome')['executable_path'] == '/custom/chrome'


def test_no_container_override_keeps_playwright_default(monkeypatch):
    monkeypatch.delenv('PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH', raising=False)
    assert 'executable_path' not in _launch_options(None)
