# -*- coding: utf-8 -*-
"""Plugin discovery, lifecycle management, and isolated event dispatch."""
from __future__ import annotations

import importlib.util
import inspect
import os
import sys
from pathlib import Path
from typing import Any

import xh_config as xc
from plugin_api import (
    PLUGIN_API_VERSION,
    BasePlugin,
    ChannelPlugin,
    MessageEvent,
    PluginContext,
    PluginMeta,
    PluginResult,
)


def extract_plain_text(raw_event: dict[str, Any]) -> str:
    """Extract clean plain text from an OneBot v11 message payload."""
    msg = raw_event.get("message")
    if isinstance(msg, list):
        parts: list[str] = []
        for seg in msg:
            if isinstance(seg, dict) and seg.get("type") == "text":
                txt = str((seg.get("data") or {}).get("text") or "")
                if txt:
                    parts.append(txt)
        if parts:
            return "".join(parts).strip()
    return str(raw_event.get("raw_message") or (msg if isinstance(msg, str) else "") or "").strip()


def normalize_onebot_event(raw_event: dict[str, Any], cfg: dict[str, Any]) -> MessageEvent:
    """Convert an OneBot v11 event dict into a normalized `MessageEvent`."""
    gid = int(raw_event.get("group_id") or 0)
    uid = int(raw_event.get("user_id") or 0)
    owner_qq = int(cfg.get("owner_qq") or 0)
    sender = raw_event.get("sender") if isinstance(raw_event.get("sender"), dict) else {}
    sender_name = str(sender.get("card") or sender.get("nickname") or uid)
    channel_type = "group" if gid else "private"
    route_key = f"group_{gid}" if gid else f"private_{uid}"
    return MessageEvent(
        platform="qq",
        channel_type=channel_type,
        route_key=route_key,
        user_id=str(uid),
        group_id=str(gid) if gid else "",
        sender_name=sender_name,
        text=extract_plain_text(raw_event),
        message_id=str(raw_event.get("message_id") or ""),
        is_owner=(uid > 0 and uid == owner_qq),
        raw=dict(raw_event),
    )


def parse_command(text: str) -> tuple[str, str] | None:
    """Parse `/cmd args` style text into `(command, args)` if present."""
    stripped = (text or "").strip()
    if not stripped.startswith("/") or len(stripped) < 2:
        return None
    body = stripped[1:].strip()
    if not body:
        return None
    parts = body.split(None, 1)
    cmd = parts[0].lower()
    args = parts[1].strip() if len(parts) > 1 else ""
    return cmd, args


class PluginManager:
    """Loads, manages, and dispatches events to XingHui plugins with fault isolation."""

    def __init__(self, plugins_dir: Path | None = None) -> None:
        env_dir = os.getenv("XINGHUI_PLUGINS_DIR", "").strip()
        if plugins_dir is not None:
            self.plugins_dir = Path(plugins_dir)
        elif env_dir:
            self.plugins_dir = Path(env_dir)
        elif (xc.ROOT / "plugins").is_dir():
            self.plugins_dir = xc.ROOT / "plugins"
        else:
            self.plugins_dir = xc.CODE / "plugins"
        self._plugins: list[BasePlugin] = []
        self._loaded: bool = False
        self._ctx: PluginContext | None = None

    @property
    def plugins(self) -> list[BasePlugin]:
        return list(self._plugins)

    def build_context(self, cfg: dict[str, Any] | None = None) -> PluginContext:
        cfg = cfg or {}
        return PluginContext(
            mode=str(cfg.get("mode") or "basic"),
            bot_name=str(cfg.get("bot_name") or "助手"),
            owner_qq=int(cfg.get("owner_qq") or 0),
            data_dir=xc.DATA,
            loaded_plugins_provider=self.list_plugins,
        )

    def register(self, plugin: BasePlugin) -> None:
        """Register an instantiated plugin, keeping execution order sorted by priority."""
        if not isinstance(plugin, BasePlugin):
            raise TypeError(f"Plugin must inherit BasePlugin, got {type(plugin).__name__}")
        meta = getattr(plugin, "meta", None)
        if not isinstance(meta, PluginMeta) or not meta.name:
            raise ValueError(f"Plugin {type(plugin).__name__} must define a valid PluginMeta")
        if any(p.meta.name == meta.name for p in self._plugins):
            raise ValueError(f"Duplicate plugin name: {meta.name!r}")
        self._plugins.append(plugin)
        self._plugins.sort(key=lambda p: (p.meta.priority, p.meta.name))

    def _discover_module_plugins(self, file_path: Path) -> list[BasePlugin]:
        import hashlib

        digest = hashlib.sha1(str(file_path.resolve()).encode("utf-8")).hexdigest()[:10]
        module_name = f"xinghui_plugin_{file_path.stem}_{digest}"
        spec = importlib.util.spec_from_file_location(module_name, file_path)
        if spec is None or spec.loader is None:
            return []
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        try:
            spec.loader.exec_module(module)
        except Exception:
            sys.modules.pop(module_name, None)
            raise

        found: list[BasePlugin] = []
        factory = getattr(module, "create_plugin", None)
        if callable(factory):
            obj = factory()
            if isinstance(obj, BasePlugin):
                found.append(obj)
            elif isinstance(obj, (list, tuple)):
                found.extend(item for item in obj if isinstance(item, BasePlugin))
            return found

        for _, cls in inspect.getmembers(module, inspect.isclass):
            if (
                issubclass(cls, BasePlugin)
                and cls not in (BasePlugin, ChannelPlugin)
                and not inspect.isabstract(cls)
                and cls.__module__ == module.__name__
            ):
                found.append(cls())
        return found

    def inspect_directory(self, *, allow_list: list[str] | None = None) -> list[dict[str, Any]]:
        """Side-effect-free plugin inventory discovery (does not invoke `on_load`)."""
        if not self.plugins_dir.is_dir():
            return []
        discovered_all: list[BasePlugin] = []
        seen: set[str] = set()
        for py_file in sorted(self.plugins_dir.glob("*.py")):
            if py_file.name.startswith("_"):
                continue
            try:
                plugins = self._discover_module_plugins(py_file)
            except Exception:
                continue
            for p in plugins:
                meta = getattr(p, "meta", None)
                if not isinstance(meta, PluginMeta) or not meta.name or meta.name in seen:
                    continue
                if allow_list and meta.name not in allow_list:
                    continue
                seen.add(meta.name)
                discovered_all.append(p)
        discovered_all.sort(key=lambda p: (p.meta.priority, p.meta.name))
        return [
            {
                "name": p.meta.name,
                "version": p.meta.version,
                "description": p.meta.description,
                "api_version": p.meta.api_version,
                "priority": p.meta.priority,
                "commands": list(p.meta.commands),
                "kind": "channel" if isinstance(p, ChannelPlugin) else "extension",
            }
            for p in discovered_all
        ]

    async def load_from_directory(
        self,
        cfg: dict[str, Any] | None = None,
        *,
        allow_list: list[str] | None = None,
    ) -> list[str]:
        """Discover `.py` plugins in `self.plugins_dir`, register them, and run `on_load`."""
        self._ctx = self.build_context(cfg)
        loaded_names: list[str] = []
        if not self.plugins_dir.is_dir():
            self._loaded = True
            return loaded_names

        for py_file in sorted(self.plugins_dir.glob("*.py")):
            if py_file.name.startswith("_"):
                continue
            try:
                discovered = self._discover_module_plugins(py_file)
            except Exception as exc:
                print(f"[plugin-manager] failed to import {py_file.name}: {type(exc).__name__}: {exc}", flush=True)
                continue
            for plugin in discovered:
                if allow_list and plugin.meta.name not in allow_list:
                    continue
                try:
                    self.register(plugin)
                    await plugin.on_load(self._ctx)
                    loaded_names.append(plugin.meta.name)
                except Exception as exc:
                    self._plugins = [p for p in self._plugins if p is not plugin]
                    print(
                        f"[plugin-manager] failed to initialize {getattr(plugin, 'meta', None)}: "
                        f"{type(exc).__name__}: {exc}",
                        flush=True,
                    )
        self._loaded = True
        return loaded_names

    async def startup_registered(self, cfg: dict[str, Any] | None = None) -> None:
        """Run `on_load` for programmatically registered plugins."""
        self._ctx = self.build_context(cfg)
        for plugin in list(self._plugins):
            try:
                await plugin.on_load(self._ctx)
            except Exception as exc:
                print(f"[plugin-manager] on_load error in {plugin.meta.name}: {type(exc).__name__}: {exc}", flush=True)
        self._loaded = True

    async def shutdown(self) -> None:
        """Gracefully unload all registered plugins."""
        for plugin in reversed(self._plugins):
            try:
                await plugin.on_unload()
            except Exception as exc:
                print(f"[plugin-manager] on_unload error in {plugin.meta.name}: {type(exc).__name__}: {exc}", flush=True)
        self._plugins.clear()
        self._loaded = False

    def list_plugins(self) -> list[dict[str, Any]]:
        return [
            {
                "name": p.meta.name,
                "version": p.meta.version,
                "description": p.meta.description,
                "api_version": p.meta.api_version,
                "priority": p.meta.priority,
                "commands": list(p.meta.commands),
                "kind": "channel" if isinstance(p, ChannelPlugin) else "extension",
            }
            for p in self._plugins
        ]

    async def dispatch_event(
        self,
        event: MessageEvent,
        cfg: dict[str, Any] | None = None,
    ) -> PluginResult:
        """Run command handlers and message hooks in priority order with fault isolation."""
        if not self._plugins:
            return PluginResult(handled=False)

        ctx = self._ctx or self.build_context(cfg)
        merged_meta: dict[str, Any] = {}

        parsed = parse_command(event.text)
        if parsed is not None:
            cmd, args = parsed
            for plugin in self._plugins:
                if cmd not in tuple(c.lower() for c in plugin.meta.commands):
                    continue
                try:
                    res = await plugin.on_command(cmd, args, event, ctx)
                except Exception as exc:
                    print(
                        f"[plugin-manager] command /{cmd} failed in {plugin.meta.name}: "
                        f"{type(exc).__name__}: {exc}",
                        flush=True,
                    )
                    continue
                if isinstance(res, PluginResult):
                    merged_meta.update(res.metadata)
                    if res.modified_text is not None:
                        event.text = res.modified_text
                    if res.handled:
                        return PluginResult(
                            handled=True,
                            reply=res.reply,
                            modified_text=event.text,
                            metadata=merged_meta,
                        )

        for plugin in self._plugins:
            try:
                res = await plugin.on_message(event, ctx)
            except Exception as exc:
                print(
                    f"[plugin-manager] on_message failed in {plugin.meta.name}: "
                    f"{type(exc).__name__}: {exc}",
                    flush=True,
                )
                continue
            if isinstance(res, PluginResult):
                merged_meta.update(res.metadata)
                if res.modified_text is not None:
                    event.text = res.modified_text
                if res.handled:
                    return PluginResult(
                        handled=True,
                        reply=res.reply,
                        modified_text=event.text,
                        metadata=merged_meta,
                    )

        return PluginResult(
            handled=False,
            modified_text=event.text,
            metadata=merged_meta,
        )


def plugins_enabled(cfg: dict[str, Any]) -> bool:
    """Return True if plugins are enabled via config or `XINGHUI_ENABLE_PLUGINS=1`."""
    env_flag = os.getenv("XINGHUI_ENABLE_PLUGINS", "").strip().lower()
    if env_flag in ("1", "true", "yes", "on"):
        return True
    if env_flag in ("0", "false", "no", "off"):
        return False
    return bool(cfg.get("enable_plugins", False))


_DEFAULT_MANAGER = PluginManager()


def get_plugin_manager() -> PluginManager:
    return _DEFAULT_MANAGER


__all__ = [
    "PLUGIN_API_VERSION",
    "PluginManager",
    "extract_plain_text",
    "get_plugin_manager",
    "normalize_onebot_event",
    "parse_command",
    "plugins_enabled",
]
