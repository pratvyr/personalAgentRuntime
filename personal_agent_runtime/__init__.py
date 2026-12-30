"""personal-agent-runtime: an approval-gated workflow automator.

Events (schedule / file / webhook-style) match rules; rules either name
actions directly or ask a planner (mock LLM offline) for steps; steps become
proposals; a human approves; mock connectors produce drafts. Stdlib only.
"""

from .config import Config, load_config, validate_config
from .models import Event, PlanStep, Proposal
from .planner import MockPlanner
from .runtime import Runtime

__all__ = ["Config", "Event", "MockPlanner", "PlanStep", "Proposal",
           "Runtime", "load_config", "validate_config"]
__version__ = "0.1.0"
