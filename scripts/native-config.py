#!/usr/bin/env python3
"""Read native Claude plugin options."""
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'codex/scripts'))
import autoselect
from claude_config import effective


if __name__ == '__main__':
    try:
        if len(sys.argv) not in (2, 3):
            raise ValueError('Usage: native-config.py CONFIG [LANE]')
        lane_and_context = (sys.argv[2] if len(sys.argv) == 3 else None, Path.cwd(),
                            os.getenv('ARCH_ADVISOR_TASK_CLASS', 'general'))
        config = effective(Path(sys.argv[1]), *lane_and_context)
        # The first lane call makes the first choice if the background check has not.
        lanes = config['lanes']
        if any(entry.get('_automatic') and not entry['model']
               for entry in ([lanes[sys.argv[2]]] if len(sys.argv) == 3 and sys.argv[2] in lanes else lanes.values())):
            autoselect.ensure()
            config = effective(Path(sys.argv[1]), *lane_and_context)
        print(json.dumps(config))
    except (ValueError, KeyError, TypeError, OSError) as error:
        print(f'arch-advisor: {error}', file=sys.stderr)
        sys.exit(3)
