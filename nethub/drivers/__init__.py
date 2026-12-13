"""Driver registry. Built-in drivers live in this package; drop extra *.py files into
NETHUB_PLUGIN_DIR (default /var/lib/nethub/plugins) and they are loaded at start-up."""
import importlib
import importlib.util
import logging
import pkgutil

from .. import config
from .base import Driver, DriverError  # noqa: F401

log = logging.getLogger("nethub.drivers")
REGISTRY = {}
_loaded = False


def register(cls):
    REGISTRY[cls.key] = cls
    return cls


def load_all(force=False):
    global _loaded
    if _loaded and not force:
        return REGISTRY
    for m in pkgutil.iter_modules(__path__):
        if m.name not in ("base", "cli"):
            importlib.import_module(f"{__name__}.{m.name}")
    pd = config.PLUGIN_DIR
    if pd.is_dir():
        for f in sorted(pd.glob("*.py")):
            try:
                spec = importlib.util.spec_from_file_location(f"nethub_plugin_{f.stem}", f)
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
            except Exception:
                log.exception("plugin %s failed to load", f)
    _loaded = True
    return REGISTRY


def get(key):
    load_all()
    return REGISTRY.get(key) or REGISTRY["generic"]


def describe():
    load_all()
    return [{"key": c.key, "vendor": c.vendor, "label": c.label, "capabilities": sorted(c.capabilities),
             "notes": c.notes} for c in sorted(REGISTRY.values(), key=lambda c: (c.vendor, c.key))]


def detect(sysdescr, sysobjid=""):
    """Best-effort driver guess from SNMP identity."""
    load_all()
    for c in REGISTRY.values():
        if c.key not in ("generic", "snmp") and c.matches(sysdescr or "", sysobjid or ""):
            return c.key
    return "snmp"
