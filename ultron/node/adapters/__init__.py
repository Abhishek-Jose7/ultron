"""Cross-platform OS capability adapters."""

from __future__ import annotations

import sys
from pathlib import Path

from ultron.node.adapters.base import PlatformAdapter


def build_platform_adapter(
    data_dir: Path,
    *,
    managed_browser: bool = False,
    browser_channel: str = "chrome",
    cdp_url: str = "http://127.0.0.1:9222",
) -> PlatformAdapter:
    if sys.platform == "win32":
        from ultron.node.adapters.windows import WindowsAdapter

        return WindowsAdapter(
            data_dir,
            managed_browser=managed_browser,
            browser_channel=browser_channel,
            cdp_url=cdp_url,
        )
    from ultron.node.adapters.posix import PosixAdapter

    return PosixAdapter(
        data_dir,
        managed_browser=managed_browser,
        browser_channel=browser_channel,
        cdp_url=cdp_url,
    )
