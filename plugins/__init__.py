"""XingHui drop-in plugins directory.

Any top-level `.py` file (not starting with `_`) that subclasses `BasePlugin`
or exposes `create_plugin()` is automatically discovered when `enable_plugins`
is set to `true` in `active_brain.json` (or `XINGHUI_ENABLE_PLUGINS=1`).
"""
