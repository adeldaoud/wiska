import logging
from dataclasses import dataclass, field
from utils import ConfigManager

logger = logging.getLogger("wiska")


@dataclass
class Mode:
    name: str
    description: str = ""
    whisper_model: str = None
    language: str = None
    ai_prompt: str = None
    vocabulary: str = None
    shell_command: str = None


class ModeManager:
    def __init__(self):
        self._modes: dict[str, Mode] = {}
        self._active: str = "dictation"
        self._load()

    def _load(self):
        modes_cfg = ConfigManager.get_config_section('modes') or {}
        self._active = modes_cfg.get('active_mode', 'dictation')
        definitions = modes_cfg.get('definitions', {})
        for name, cfg in definitions.items():
            if not isinstance(cfg, dict):
                continue
            self._modes[name] = Mode(
                name=name,
                description=cfg.get('description', ''),
                whisper_model=cfg.get('whisper_model'),
                language=cfg.get('language'),
                ai_prompt=cfg.get('ai_prompt'),
                vocabulary=cfg.get('vocabulary'),
                shell_command=cfg.get('shell_command'),
            )
        if not self._modes:
            self._modes['dictation'] = Mode(name='dictation', description='General dictation')
            self._active = 'dictation'

    def get_active(self) -> Mode:
        return self._modes.get(self._active, next(iter(self._modes.values())))

    def set_active(self, name: str):
        if name in self._modes:
            self._active = name
            logger.debug("Switched to mode: %s", name)

    def list_modes(self) -> list[str]:
        return list(self._modes.keys())

    def get_mode(self, name: str) -> Mode | None:
        return self._modes.get(name)
