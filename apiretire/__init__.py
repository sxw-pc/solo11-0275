from . import service,consumer,retire

class _LazyModule:
    """Import a handler module on first use so `python -m` runs stay clean."""
    def __init__(self,name):self._name=name
    def __getattr__(self,item):
        import importlib
        return getattr(importlib.import_module(self._name),item)

MODULES={'service':service,'consumer':consumer,'retire':retire,'bridge':_LazyModule('apiretire.batch_bridge')}
