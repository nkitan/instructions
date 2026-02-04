"""
Skills submodule for parsing, indexing, searching, and generating skills.

This module provides comprehensive skill management for AI coding platforms
including Claude Code, Antigravity, GitHub Copilot, and Gemini CLI.
"""

from mcp_server.skills.parser import (
    Platform,
    Skill,
    SkillMetadata,
    SkillParser,
    SkillParseError,
    parse_skill,
)
from mcp_server.skills.indexer import (
    SkillIndexer,
    SkillSearchResult,
    IndexingStats,
    get_indexer,
    search_skills,
)
from mcp_server.skills.generator import (
    SkillGenerator,
    GeneratedSkill,
    generate_skill,
    convert_skill,
    get_generator,
)

__all__ = [
    # Parser
    "Platform",
    "Skill",
    "SkillMetadata",
    "SkillParser",
    "SkillParseError",
    "parse_skill",
    # Indexer
    "SkillIndexer",
    "SkillSearchResult",
    "IndexingStats",
    "get_indexer",
    "search_skills",
    # Generator
    "SkillGenerator",
    "GeneratedSkill",
    "generate_skill",
    "convert_skill",
    "get_generator",
]
