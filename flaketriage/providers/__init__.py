"""CI providers.

GitHub Actions and GitLab CI both expose retry history. A provider turns
that history into the same run and job records the rest of the pipeline
already understands. Nothing under this package writes to a CI server.
"""

from .model import Confirmed, Job, Run, Workflow

__all__ = ["Confirmed", "Job", "Run", "Workflow"]
