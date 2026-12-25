"""Open and close the installed Linux desktop in a disposable display and home."""

from __future__ import annotations

import os
import sys
import tempfile
import time
from typing import Any
from unittest.mock import patch


def main() -> None:
    """Exercise private-mode WebKit with the real launcher, listener and installed assets."""
    with tempfile.TemporaryDirectory() as temp:
        for name in ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME"):
            os.environ[name] = temp
        # Mesa may otherwise create new shader cache files during WebKit shutdown.
        os.environ.update(
            PYWEBVIEW_GUI="gtk", LIBGL_ALWAYS_SOFTWARE="1", MESA_SHADER_CACHE_DISABLE="true"
        )
        # Ubuntu 24.04's system GTK bindings match the Python 3.12 desktop job.
        if "--bundled" not in sys.argv:
            sys.path.append("/usr/lib/python3/dist-packages")
        import webview

        if "--bundled" in sys.argv:
            from importlib import import_module
            from pathlib import Path

            gi = import_module("gi")
            for module in (gi, webview):
                if not Path(module.__file__).is_relative_to(sys.prefix):
                    raise RuntimeError("Renderer was imported from outside the package.")

        from chemrefine import compute, desktop

        # Populate the disposable home only. Never connect or submit a job in this smoke test.
        compute.add({"kind": "cluster", "name": "Demo", "host": "sample.invalid", "max_cores": 4})

        create = webview.create_window
        ready: list[bool] = []

        def watch(*args: Any, **kwargs: Any) -> Any:
            """Wait for authenticated application state before dismissing the window."""
            window = create(*args, **kwargs)

            def loaded() -> None:
                """A blank window or an unconsumed launch code must fail the job."""
                try:
                    for _ in range(100):
                        if window.evaluate_js(
                            "document.body.innerText.includes('Workflow library') && "
                            "document.body.innerText.includes('Projects') && "
                            "location.search === '' && location.hash === ''"
                        ):
                            window.evaluate_js(
                                """Array.from(document.querySelectorAll('.workspace-nav button'))
                                .find(b=>b.textContent.trim()==='Compute').click();true"""
                            )
                            for _ in range(100):
                                if window.evaluate_js(
                                    """document.body.innerText.includes('Water reference') &&
                                    document.body.innerText.includes('Jobs & results') &&
                                    !!document.querySelector('.sd-build').textContent"""
                                ):
                                    ready.append(True)
                                    break
                                time.sleep(0.1)
                            break
                        time.sleep(0.1)
                finally:
                    window.destroy()

            window.events.loaded += loaded
            return window

        with (
            patch.object(webview, "create_window", watch),
            patch.object(desktop, "_browser", side_effect=RuntimeError("Native launch failed")),
        ):
            if desktop.main() or not ready:
                raise RuntimeError("The installed WebKit window did not reach the library.")


if __name__ == "__main__":
    main()
