"""GitLab CI, read through the REST API v4.

The client speaks HTTP with the standard library. It lists pipelines and
retried jobs, downloads job traces and artifact archives, and follows
pagination. It has no method that creates, retries, or comments on
anything.
"""

from .client import GitLabClient
from .provider import GitLabProvider

__all__ = ["GitLabClient", "GitLabProvider"]
