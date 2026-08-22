import yaml
import os
import sys


_SOURCE_DIR = os.path.dirname(os.path.abspath(__file__))
_SOURCE_CONFIG_PATH = os.path.join(_SOURCE_DIR, 'config.yaml')
_SOURCE_SCHEMA_PATH = os.path.join(_SOURCE_DIR, 'config_schema.yaml')
_INSTALLED_DATA_DIR = os.path.join(sys.prefix, 'wiska-data')
_USER_CONFIG_PATH = (_SOURCE_CONFIG_PATH if os.path.isfile(_SOURCE_SCHEMA_PATH)
                     else os.path.join(os.path.expanduser('~'), '.wiska',
                                       'config.yaml'))

class ConfigManager:
    _instance = None

    def __init__(self):
        """Initialize the ConfigManager instance."""
        self.config = None
        self.schema = None

    @classmethod
    def initialize(cls, schema_path=None):
        """Initialize the ConfigManager with the given schema path."""
        if cls._instance is None:
            cls._instance = cls()
            cls._instance.schema = cls._instance.load_config_schema(schema_path)
            cls._instance.config = cls._instance.load_default_config()
            cls._instance.load_user_config()

    @classmethod
    def get_schema(cls):
        """Get the configuration schema."""
        if cls._instance is None:
            raise RuntimeError("ConfigManager not initialized")
        return cls._instance.schema

    @classmethod
    def get_config_section(cls, *keys):
        """Get a specific section of the configuration."""
        if cls._instance is None:
            raise RuntimeError("ConfigManager not initialized")

        section = cls._instance.config
        for key in keys:
            if isinstance(section, dict) and key in section:
                section = section[key]
            else:
                return {}
        return section

    @classmethod
    def get_config_value(cls, *keys):
        """Get a specific configuration value using nested keys."""
        if cls._instance is None:
            raise RuntimeError("ConfigManager not initialized")

        value = cls._instance.config
        for key in keys:
            if isinstance(value, dict) and key in value:
                value = value[key]
            else:
                return None
        return value

    @classmethod
    def set_config_value(cls, value, *keys):
        """Set a specific configuration value using nested keys."""
        if cls._instance is None:
            raise RuntimeError("ConfigManager not initialized")

        config = cls._instance.config
        for key in keys[:-1]:
            if key not in config:
                config[key] = {}
            elif not isinstance(config[key], dict):
                config[key] = {}
            config = config[key]
        config[keys[-1]] = value

    @staticmethod
    def load_config_schema(schema_path=None):
        """Load the configuration schema from a YAML file."""
        if schema_path is None:
            installed_schema = os.path.join(_INSTALLED_DATA_DIR, 'config_schema.yaml')
            schema_path = (_SOURCE_SCHEMA_PATH
                           if os.path.isfile(_SOURCE_SCHEMA_PATH)
                           else installed_schema)

        with open(schema_path, 'r') as file:
            schema = yaml.safe_load(file)
        return schema

    def load_default_config(self):
        """Load default configuration values from the schema."""
        def extract_value(item):
            if isinstance(item, dict):
                if 'value' in item:
                    return item['value']
                else:
                    return {k: extract_value(v) for k, v in item.items()}
            return item

        config = {}
        for category, settings in self.schema.items():
            config[category] = extract_value(settings)
        return config

    def load_user_config(self, config_path=None):
        """Load user configuration and merge with default config.

        Merge strategy: schema defaults are loaded first, then the user's
        config.yaml is overlaid on top. This means:
        - New schema keys automatically appear (user config doesn't have
          them, so the default survives)
        - User-set values override schema defaults
        - Removed schema keys stay if the user had them (harmless)

        After merging, we auto-save if the schema added new keys — so the
        user's config.yaml stays current without manual intervention.
        This is how modes, new options, and schema changes propagate
        across all machines after git pull + restart.
        """
        if config_path is None:
            config_path = _USER_CONFIG_PATH

        def deep_update(source, overrides):
            for key, value in overrides.items():
                if isinstance(value, dict) and key in source and isinstance(source[key], dict):
                    deep_update(source[key], value)
                else:
                    source[key] = value

        # Snapshot defaults before merge to detect new keys
        import copy
        defaults_snapshot = copy.deepcopy(self.config)

        if config_path and os.path.isfile(config_path):
            try:
                with open(config_path, 'r', encoding='utf-8') as file:
                    user_config = yaml.safe_load(file)
                    if user_config:
                        deep_update(self.config, user_config)
            except yaml.YAMLError:
                print("Error in configuration file. Using default configuration.")

        # Removed providers must fail closed on upgrade. In particular, the
        # legacy tool-capable Codex provider is outside Wiska's text-only
        # boundary. Persist the safe migration so
        # Settings never reopens with an invalid, invisible dropdown value.
        provider_migrated = False
        ai_config = self.config.get('ai_processing', {})
        provider_meta = (self.schema.get('ai_processing', {})
                         .get('provider', {}))
        valid_providers = set(provider_meta.get('options', []))
        configured_provider = ai_config.get('provider')
        provider_is_valid = (
            isinstance(configured_provider, str)
            and configured_provider in valid_providers
        )
        if valid_providers and not provider_is_valid:
            ai_config['provider'] = provider_meta.get('value', 'local')
            ai_config['enabled'] = False
            provider_migrated = True

        # Auto-save if schema introduced new keys that the user config
        # didn't have — keeps config.yaml current across git pulls.
        if config_path and os.path.isfile(config_path):
            try:
                with open(config_path, 'r', encoding='utf-8') as file:
                    user_raw = yaml.safe_load(file) or {}
                if (provider_migrated
                        or self._has_new_keys(defaults_snapshot, user_raw)):
                    self.__class__.save_config(config_path)
            except Exception:
                pass

    @staticmethod
    def _has_new_keys(defaults, user_config, prefix=""):
        """Check if defaults contain keys not present in user_config."""
        for key in defaults:
            if key not in user_config:
                return True
            if isinstance(defaults[key], dict) and isinstance(user_config.get(key), dict):
                if ConfigManager._has_new_keys(defaults[key], user_config[key], f"{prefix}{key}."):
                    return True
        return False

    @classmethod
    def save_config(cls, config_path=None):
        """Save the current configuration to a YAML file."""
        if cls._instance is None:
            raise RuntimeError("ConfigManager not initialized")
        if config_path is None:
            config_path = _USER_CONFIG_PATH
        parent = os.path.dirname(os.path.abspath(config_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(config_path, 'w', encoding='utf-8') as file:
            yaml.dump(cls._instance.config, file, default_flow_style=False, allow_unicode=True)

    @classmethod
    def reload_config(cls):
        """
        Reload the configuration from the file.
        """
        if cls._instance is None:
            raise RuntimeError("ConfigManager not initialized")
        cls._instance.config = cls._instance.load_default_config()
        cls._instance.load_user_config()

    @classmethod
    def config_file_exists(cls):
        """Check if a valid config file exists."""
        return os.path.isfile(_USER_CONFIG_PATH)

    @classmethod
    def config_path(cls):
        """Absolute source-checkout or per-user installed config path."""
        return _USER_CONFIG_PATH

    @classmethod
    def console_print(cls, message):
        """Print a message to the console if enabled in the configuration."""
        if cls._instance and cls._instance.config['misc']['print_to_terminal']:
            print(message)


def build_shell_argv(template: str, text: str, mode_name: str) -> list[str]:
    """#93: build a SAFE argv for a mode's shell_command.

    The old path did `template.replace('{text}', text)` and ran the result
    with `shell=True`, so dictated text containing shell metacharacters
    (& | > ^ etc., trivially speakable or pasted) would be EXECUTED by the
    shell — a command-injection primitive.

    Here the template is tokenized ONCE (shlex, non-posix so Windows paths
    with backslashes survive), then the {text}/{mode} placeholders are
    substituted PER TOKEN afterwards. Dictated text therefore always lands
    as argument content inside a single argv element and is never parsed
    by any shell. Callers must pass the result to Popen(argv, shell=False).

    Trade-off: shell builtins and redirection (start, echo >, pipes) no
    longer work in shell_command templates — by design. Wrap such logic in
    a .bat/.ps1 file and point the template at that file instead.
    """
    import shlex
    tokens = shlex.split(template, posix=False)
    argv = []
    for tok in tokens:
        # non-posix shlex preserves surrounding quotes — strip them so
        # "C:\Program Files\app.exe" becomes one clean argv element
        if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in ('"', "'"):
            tok = tok[1:-1]
        argv.append(tok.replace('{text}', text).replace('{mode}', mode_name))
    return argv
