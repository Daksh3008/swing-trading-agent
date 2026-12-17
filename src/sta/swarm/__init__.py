"""Strategy swarm: independent expert agents that debate and route.

Public entry point: :func:`run_swarm` in :mod:`sta.swarm.orchestrator`.
"""

from .orchestrator import SwarmReport, run_swarm, sample_symbols

__all__ = ["SwarmReport", "run_swarm", "sample_symbols"]
