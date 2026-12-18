"""HTML report (simple)."""

import os
from audit.utils import ensure_dir


class HTMLReport:
    def save(self, results, path):
        ensure_dir(os.path.dirname(path))
        html = self._build(results)
       