"""JSON report."""

import json
import os
from audit.utils import ensure_dir


class JSONReport:
    def save(self, results, path):
        ensure_dir(os.path.dirname(path))
        with open(path, 'w') as f:
            json.dump({
                'checks': results,
            }, f, indent=2, default=str)
        return path