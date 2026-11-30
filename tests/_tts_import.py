import importlib
import sys
from pathlib import Path
from types import ModuleType

_PKG_DIR = Path(__file__).resolve().parent.parent / "sipstuff"


def ensure_tts_importable() -> None:
    try:
        importlib.import_module("sipstuff.tts.live")
    except ImportError:
        _import_with_stubs()


def _stub_attr(name: str) -> int | type:
    if name.isupper() or name.startswith("PJ"):
        return 0
    return type(name, (), {})


def _import_with_stubs() -> None:
    saved = {name: sys.modules.get(name) for name in ("sipstuff", "pjsua2")}
    for name in [
        n for n in sys.modules if n == "sipstuff" or (n.startswith("sipstuff.") and n != "sipstuff.sipconfig")
    ]:
        del sys.modules[name]

    pkg = ModuleType("sipstuff")
    pkg.__path__ = [str(_PKG_DIR)]
    pj = ModuleType("pjsua2")
    pj.__getattr__ = _stub_attr  # type: ignore[method-assign]
    sys.modules["sipstuff"] = pkg
    sys.modules["pjsua2"] = pj
    try:
        importlib.import_module("sipstuff.tts.tts")
        importlib.import_module("sipstuff.tts.live")
    finally:
        for name, mod in saved.items():
            if mod is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = mod
