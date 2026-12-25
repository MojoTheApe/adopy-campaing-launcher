"""BI manager map: CM_ID -> campaign manager name (ACL-3162).

The map holds employee names, so it lives only in the machine's ACL config
folder (``config.paths.get_bi_cm_map_path()``). The repo and the installer carry
a generic ``config/bi_cm_map.example.json`` that is never read as data. The
machine file is written by the one-time migration and by the team connection
sheet refresh; this module only reads.

Pandas-free on purpose: the Keitaro path (Limited QA, Generate link) reads the
map too and must not import pandas or BI code to do so.
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Dict, Optional, Union

from config import paths

log = logging.getLogger(__name__)

_LOGGED: set = set()
_LOG_LOCK = threading.Lock()


def _log_once(state: str, message: str, level: int = logging.INFO) -> None:
    with _LOG_LOCK:
        if state in _LOGGED:
            return
        _LOGGED.add(state)
    log.log(level, message)


def map_state(path: Optional[Union[str, Path]] = None) -> str:
    """"ok", "missing" or "unusable" (exists but unreadable, broken or an example). Never raises."""
    if path is None:
        from src.analysis_agent import web_bi_mapping
        try:
            shared = web_bi_mapping.load()
        except (OSError, ValueError):
            return "unusable"
        if shared is not None:
            return "ok" if shared.names else "missing"
    target = Path(path) if path is not None else Path(paths.get_bi_cm_map_path())
    if read_bi_cm_map_file(target) is not None:
        return "ok"
    try:
        return "unusable" if target.exists() else "missing"
    except OSError:
        return "unusable"


def read_bi_cm_map_file(path: Union[str, Path]) -> Optional[Dict[str, str]]:
    """Codes -> names, or None when the file is missing, unreadable, broken or an example."""
    try:
        data = Path(path).read_bytes()
    except OSError:
        return None
    return paths.parse_bi_cm_map(data)


def load_cm_map(path: Optional[Union[str, Path]] = None) -> Dict[str, str]:
    """CM_ID -> manager name; ``{}`` when there is no usable map. Read on every call.

    Never raises for a bad file: a missing or broken map means rows without a
    manager, exactly like an empty map. Logs the state once per process, with
    no names.
    """
    if path is None:
        from src.analysis_agent import web_bi_mapping
        try:
            shared = web_bi_mapping.load()
        except (OSError, ValueError):
            _log_once("web-unusable", "Shared Web BI map is unusable", logging.WARNING)
            return {}
        if shared is not None:
            return shared.names
    target = Path(path) if path is not None else Path(paths.get_bi_cm_map_path())
    codes = read_bi_cm_map_file(target)
    if codes is None:
        state = map_state(target)
        _log_once(state, f"BI manager map is {state}; BI rows without a mapped manager are left out",
                  logging.INFO if state == "missing" else logging.WARNING)
        return {}
    _log_once("ok", f"BI manager map loaded ({len(codes)} codes)")
    return codes
