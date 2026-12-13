"""Lifetime guard for the workbench's spawn-based computation pools."""
from __future__ import annotations

import os
from multiprocessing import parent_process
from threading import Thread


def watch_pool_parent() -> None:
    """Leave normal pool shutdown alone, but never outlive a dead host.

    An idle executor can keep its own queue pipe open after the GUI crashes.
    Wait on multiprocessing's parent sentinel (a process handle on Windows),
    which stays bound to the original parent even if its PID is reused.
    Only use this in compute workers. The host owns persistent writes.
    """
    parent = parent_process()
    if parent is None:
        return

    def wait_for_parent() -> None:
        parent.join()
        # The result consumer and the pool manager are both gone. Teardown
        # through Python may itself block on their queues.
        os._exit(1)

    Thread(target=wait_for_parent, name="pool-parent-watch", daemon=True).start()
