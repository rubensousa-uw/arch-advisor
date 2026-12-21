#!/usr/bin/env python3
"""Read native Claude plugin options."""
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'codex/scripts'))
from claude_config import effective


if __name__ == '__main__':
    try:
        if len(sys.argv) not in (2, 3):
            raise ValueError('Usage: native-config.py CONFIG [LANE]')
        print(json.dumps(effective(Path(sys.argv[1]), sys.argv[2] if len(sys.argv) == 3 else None,
                                   Path.cwd(), os.getenv('ARCH_ADVISOR_TASK_CLASS', 'general'))))
    except (ValueError, KeyError, TypeError, OSError) as error:
        print(f'arch-advisor: {error}', file=sys.stderr)
        sys.exit(3)
