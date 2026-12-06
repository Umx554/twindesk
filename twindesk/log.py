import logging
import logging.handlers
import os
import sys

log = logging.getLogger("twindesk")


def setup(log_dir: str, verbose: bool = False) -> str:
    os.makedirs(log_dir, exist_ok=True)
    path = os.path.join(log_dir, "twindesk.log")
    log.setLevel(logging.DEBUG if verbose else logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s [%(threadName)s] %(message)s")
    fh = logging.handlers.RotatingFileHandler(path, maxBytes=1_000_000, backupCount=2, encoding="utf-8")
    fh.setFormatter(fmt)
    log.addHandler(fh)
    if sys.stderr is not None:  # pythonw.exe has no console
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        log.addHandler(sh)
    return path
