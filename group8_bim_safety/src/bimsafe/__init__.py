"""bimsafe — BIM-linked safety-inspection agent for 6/F of HKUST GGT (CIVL 5220, Group 8).

Inspection records are checked against a construction-safety checklist by deterministic
rules; locations resolve through an IFC-derived registry and cached BIM context; a
tool-calling agent (LLM or offline planner) explains the results. Statuses are decided
only by :mod:`bimsafe.rules` and every report is reviewed by a human inspector.
"""
from __future__ import annotations

__version__ = "1.0.0"

__all__ = ["__version__"]
