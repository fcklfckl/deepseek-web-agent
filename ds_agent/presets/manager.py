from __future__ import annotations

import importlib.util
import inspect
from pathlib import Path
from types import ModuleType
from typing import Any

from ds_agent.config import Settings
from ds_agent.errors import ConfigError
from ds_agent.presets.base import AgentPreset, PresetInfo
from ds_agent.presets.research import ResearchPreset
from ds_agent.prompts import build_system_prompt
from ds_agent.registry import ToolRegistry


class PresetManager:
    """Discover presets, then activate only the names explicitly selected by config."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self._presets: dict[str, AgentPreset] = {
            "research": ResearchPreset(),
        }
        self._sources: dict[str, str] = {"research": "builtin"}
        self.active_names: tuple[str, ...] = ()
        self._discover_external_presets()

    def _discover_external_presets(self) -> None:
        for directory in self.settings.plugin_dirs:
            if not directory.exists():
                continue
            if not directory.is_dir():
                raise ConfigError(f"插件路径不是目录: {directory}")
            for path in sorted(directory.glob("*.py")):
                if path.name.startswith("_"):
                    continue
                module = _load_module(path)
                preset = _preset_from_module(module, path)
                if preset.name in self._presets:
                    raise ConfigError(
                        f"预设名冲突: {preset.name!r} 同时来自 "
                        f"{self._sources[preset.name]} 和 {path}"
                    )
                self._presets[preset.name] = preset
                self._sources[preset.name] = str(path)

    def available(self) -> list[PresetInfo]:
        return [
            self._presets[name].info(self._sources[name])
            for name in sorted(self._presets)
        ]

    def build(self) -> tuple[ToolRegistry, str]:
        registry = ToolRegistry()
        prompts: list[str] = []
        active: list[str] = []
        if len(set(self.settings.presets)) != len(self.settings.presets):
            raise ConfigError("PRESETS 中存在重复项")
        for name in self.settings.presets:
            preset = self._presets.get(name)
            if preset is None:
                names = ", ".join(sorted(self._presets))
                raise ConfigError(f"未知预设 {name!r}；可用预设: {names}")
            try:
                preset.register(registry, self.settings)
            except (ValueError, ConfigError) as exc:
                raise ConfigError(f"预设 {name!r} 注册失败: {exc}") from exc
            prompts.append(preset.system_prompt(self.settings))
            active.append(name)
        self.active_names = tuple(active)
        return registry, build_system_prompt(prompts)


def _load_module(path: Path) -> ModuleType:
    module_name = f"ds_agent_external_preset_{abs(hash(path.resolve()))}"
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ConfigError(f"无法加载插件 {path}")
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        raise ConfigError(f"插件 {path} 加载失败: {type(exc).__name__}: {exc}") from exc
    return module


def _preset_from_module(module: ModuleType, path: Path) -> AgentPreset:
    candidate: Any = getattr(module, "PRESET", None)
    if candidate is None and callable(getattr(module, "get_preset", None)):
        candidate = module.get_preset()
    if inspect.isclass(candidate) and issubclass(candidate, AgentPreset):
        candidate = candidate()
    if not isinstance(candidate, AgentPreset):
        raise ConfigError(
            f"插件 {path} 必须导出 AgentPreset 实例、子类或 get_preset()"
        )
    if not candidate.name or not candidate.name.replace("-", "").replace("_", "").isalnum():
        raise ConfigError(f"插件 {path} 的 preset.name 无效")
    return candidate
