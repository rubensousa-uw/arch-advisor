#!/usr/bin/env python3
"""Read native Claude plugin options; never write settings or call a model."""
import json
import os
from pathlib import Path
import autoselect
import catalog

ROOT = Path(__file__).resolve().parents[2]

PLUGIN_ID = 'arch-advisor@arch-advisor'
PREFIXES = {'routine': 'routine', 'complex': 'complex', '2nd-advisor': 'second_opinion'}


def read_object(path):
    try:
        data = json.loads(path.read_text())
    except (ValueError, OSError) as error:
        # Don't include full settings or decoder fragments: other plugins may
        # have credentials in the same file.
        raise ValueError(f'Cannot read valid JSON from {path}') from error
    if not isinstance(data, dict):
        raise ValueError(f'Expected an object in {path}')
    return data


def config_path(workspace):
    if os.getenv('ARCH_ADVISOR_CONFIG'):
        return workspace / os.environ['ARCH_ADVISOR_CONFIG']
    user = Path(os.environ.get('CLAUDE_CONFIG_DIR', str(Path.home() / '.claude')))
    for path in (workspace / '.arch-advisor/lanes.json', user / 'arch-advisor/lanes.json'):
        if path.is_file():
            return path
    return ROOT / 'config/lanes.json'


def base_config(config_path, lane, workspace):
    config = read_object(config_path)
    # Preserve deliberately scoped/explicit lane overrides. Native user choices
    # take precedence over legacy user preferences and the shipped defaults.
    if os.environ.get('ARCH_ADVISOR_CONFIG') or config_path.resolve() == (workspace / '.arch-advisor/lanes.json').resolve():
        return config
    user_root = Path(os.environ.get('CLAUDE_CONFIG_DIR', str(Path.home() / '.claude'))).expanduser()
    settings_path = user_root / 'settings.json'
    if not settings_path.exists():
        return config
    settings = read_object(settings_path)
    plugins = settings.get('pluginConfigs', {})
    if not isinstance(plugins, dict):
        raise ValueError('pluginConfigs must be an object')
    plugin = plugins.get(PLUGIN_ID, {})
    if not isinstance(plugin, dict) or not isinstance(plugin.get('options', {}), dict):
        raise ValueError(f'Invalid native options for {PLUGIN_ID}')
    options = plugin.get('options', {})
    schema = read_object(ROOT / '.claude-plugin/plugin.json')['userConfig']
    for name, prefix in PREFIXES.items():
        if lane is not None and name != lane:
            continue
        if name not in config.get('lanes', {}):
            continue
        entry = config['lanes'][name]
        model_key, effort_key = prefix + '_model', prefix + '_effort'
        selected = options.get(model_key, 'default')
        effort = options.get(effort_key, 'default')
        if not catalog.valid_id(selected):
            raise ValueError(f'Invalid saved option {model_key}; use default, custom or a model ID in /config')
        if effort not in schema[effort_key]['options']:
            raise ValueError(f'Invalid saved option {effort_key}; choose a value in /config')
        if selected != 'default':
            model = options.get(prefix + '_custom_model', '') if selected == 'custom' else selected
            if not catalog.valid_id(model):
                raise ValueError(f'{model_key}: custom needs a valid custom model ID in /config')
            entry['model'] = model
        if effort != 'default':
            entry['default_effort'] = None if effort == 'inherit' else effort
        if selected != 'default' or effort != 'default':
            entry['_native_options_source'] = str(settings_path)
    return config


def categories(config, workspace, context):
    path = workspace / '.arch-advisor/claude-categories.json'
    if os.environ.get('ARCH_ADVISOR_CONFIG') or not path.exists():
        return config
    overrides = read_object(path).get(context, {})
    if not isinstance(overrides, dict):
        raise ValueError('Invalid category')
    for key, patch in overrides.items():
        if key not in PREFIXES or not isinstance(patch, dict) or set(patch) != {'model', 'default_effort'}:
            raise ValueError('Invalid lane override')
        entry = config['lanes'][key]
        if not catalog.valid_id(patch['model']):
            raise ValueError('Invalid category model')
        if patch['default_effort'] is not None and patch['default_effort'] not in catalog.EFFORTS:
            raise ValueError('Invalid category effort')
        entry.update(patch, _native_options_source=str(path))
    return config


def finalize(config):
    """Replace automatic lane settings with the stored choice; None leaves the Codex default in place."""
    for key, entry in config['lanes'].items():
        automatic = entry.get('model') == autoselect.AUTO
        role = 'second-opinion' if key == '2nd-advisor' else key
        entry['model'], entry['default_effort'] = autoselect.resolve(role, entry.get('model'), entry.get('default_effort'))
        if automatic:
            entry['_automatic'] = True
    return config


def allowed(config_path, model, declared, cache):
    supported = catalog.levels('codex', model, declared, cache)
    if declared is None or config_path.resolve() == ROOT / 'config/lanes.json':
        return None if declared is None else supported
    return [e for e in declared if e in supported]


def effective(config_path, lane, workspace, context):
    config = finalize(categories(base_config(config_path, lane, workspace), workspace, context))
    cache = catalog.read()
    for key, entry in config['lanes'].items():
        if lane is not None and key != lane:
            continue
        model, declared = entry['model'], entry.get('efforts')
        if not catalog.valid_id(model) and not (model is None and entry.get('_automatic')):
            raise ValueError('Invalid lane model')
        if declared is not None and (not isinstance(declared, list) or any(e not in catalog.EFFORTS for e in declared)):
            raise ValueError('Invalid declared efforts')
        entry['efforts'] = allowed(config_path, model, declared, cache)
    return config
