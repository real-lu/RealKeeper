"""Skill Registry — register, discover, and match Skills to user intents."""

from __future__ import annotations

import logging
import re
from typing import Optional

from app.skills.schema import SkillSchema

logger = logging.getLogger(__name__)

# Metric-analysis questions belong to the generic pipeline even when they
# contain a skill trigger word: "退单率为什么高" is an analytics question,
# not a review-reply request, even though both contain "退单".
_ANALYSIS_INTENT_RE = re.compile(
    r"为什么|什么原因|原因|归因|分析|趋势|对比|排名|环比|同比|率"
)


class SkillRegistry:
    """Thread-safe registry for Skill plugins.

    Skills are registered at startup. The agent router queries the registry
    to check whether an incoming intent should be handled by a Skill subgraph
    rather than the generic agent pipeline.
    """

    _skills: dict[str, SkillSchema] = {}

    @classmethod
    def register(cls, skill: SkillSchema) -> None:
        """Register a skill. Replaces any existing skill with the same name."""
        cls._skills[skill.name] = skill
        logger.info(
            "Skill registered: %s (triggers=%s, tools=%s)",
            skill.name,
            skill.intent_triggers,
            skill.required_tools,
        )

    @classmethod
    def get(cls, name: str) -> Optional[SkillSchema]:
        """Get a skill by name, or None if not found."""
        return cls._skills.get(name)

    @classmethod
    def list_all(cls) -> list[SkillSchema]:
        """Return all registered skills."""
        return list(cls._skills.values())

    @classmethod
    def match_intent(cls, query: str) -> Optional[SkillSchema]:
        """Match a user query to the best-matching skill.

        Returns the first skill whose intent_triggers have a keyword match
        in the query. Falls back to None if no skill matches — the caller
        should then route to the generic agent pipeline.

        Queries with a metric-analysis marker (为什么/趋势/对比/排名/率 …)
        never enter a skill fast path: those go to the data-analyst pipeline
        so the answer is backed by real numbers instead of a reply template.
        """
        q = query.lower()
        if _ANALYSIS_INTENT_RE.search(q):
            logger.info("Skill skipped: metric-analysis intent in query=%r", query[:80])
            return None
        for skill in cls._skills.values():
            for trigger in skill.intent_triggers:
                if trigger.lower() in q:
                    logger.info("Skill matched: %s (trigger='%s')", skill.name, trigger)
                    return skill
        return None

    @classmethod
    def clear(cls) -> None:
        """Remove all registered skills (useful for testing)."""
        cls._skills.clear()

    @classmethod
    def count(cls) -> int:
        """Return the number of registered skills."""
        return len(cls._skills)
