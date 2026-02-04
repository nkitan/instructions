"""
Skill parser for extracting metadata and content from SKILL.md files.

Supports parsing skills for multiple platforms with proper handling of
YAML frontmatter, markdown content, and platform-specific fields.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Optional

import yaml

from mcp_server.logging_config import get_logger, log_exception

logger = get_logger(__name__)


# ═══════════════════════════════════════════════════════════════════════════════
# Type Definitions
# ═══════════════════════════════════════════════════════════════════════════════

class Platform(str, Enum):
    """Supported AI coding platforms."""
    CLAUDE_CODE = "claude-code"
    ANTIGRAVITY = "antigravity"
    COPILOT = "copilot"
    GEMINI_CLI = "gemini-cli"
    UNKNOWN = "unknown"
    
    @classmethod
    def from_path(cls, path: Path) -> "Platform":
        """
        Infer platform from file path based on repository structure.
        
        Args:
            path: Path to the skill file or directory.
            
        Returns:
            Detected platform or UNKNOWN.
        """
        path_str = str(path).lower()
        
        if "anthropics-skills" in path_str or ".claude" in path_str:
            return cls.CLAUDE_CODE
        elif "google-antigravity" in path_str or ".agent/skills" in path_str:
            return cls.ANTIGRAVITY
        elif "awesome-copilot" in path_str or ".github/skills" in path_str:
            return cls.COPILOT
        elif ".gemini/skills" in path_str:
            return cls.GEMINI_CLI
        
        return cls.UNKNOWN


@dataclass(frozen=True, slots=True)
class SkillMetadata:
    """
    Extracted metadata from SKILL.md frontmatter.
    
    Immutable dataclass with slots for memory efficiency when
    storing many skills in memory.
    """
    name: str
    description: str
    platform: Platform
    
    # Platform-specific fields (Claude Code)
    disable_model_invocation: bool = False
    user_invocable: bool = True
    allowed_tools: Optional[str] = None
    context: Optional[str] = None  # "fork" for subagent execution
    agent: Optional[str] = None     # Agent type when context=fork
    model: Optional[str] = None
    argument_hint: Optional[str] = None
    
    # License info
    license: Optional[str] = None
    
    # Raw frontmatter for platform-specific extensions
    raw_frontmatter: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class SkillFolderInfo:
    """Information about the skill's folder structure."""
    has_scripts: bool = False
    has_examples: bool = False
    has_references: bool = False
    has_assets: bool = False
    additional_files: tuple[str, ...] = ()


@dataclass(slots=True)
class Skill:
    """
    Complete skill representation including metadata, content, and folder info.
    """
    metadata: SkillMetadata
    content: str
    file_path: Path
    folder_path: Path
    folder_info: SkillFolderInfo
    
    # Computed hash for deduplication
    _content_hash: Optional[str] = field(default=None, repr=False)
    
    @property
    def content_hash(self) -> str:
        """Lazy-computed content hash for deduplication."""
        if self._content_hash is None:
            import hashlib
            self._content_hash = hashlib.sha256(
                self.content.encode("utf-8")
            ).hexdigest()[:16]
        return self._content_hash
    
    @property
    def name(self) -> str:
        """Convenience accessor for skill name."""
        return self.metadata.name
    
    @property
    def description(self) -> str:
        """Convenience accessor for skill description."""
        return self.metadata.description
    
    @property
    def platform(self) -> Platform:
        """Convenience accessor for platform."""
        return self.metadata.platform


# ═══════════════════════════════════════════════════════════════════════════════
# Parsing Logic
# ═══════════════════════════════════════════════════════════════════════════════

# Regex for extracting YAML frontmatter
_FRONTMATTER_PATTERN = re.compile(
    r"^---\s*\n(.*?)\n---\s*\n(.*)$",
    re.DOTALL
)

# Fields that should be boolean
_BOOL_FIELDS = {"disable-model-invocation", "user-invocable"}

# Field name mapping (YAML uses hyphens, Python uses underscores)
_FIELD_MAP = {
    "disable-model-invocation": "disable_model_invocation",
    "user-invocable": "user_invocable",
    "allowed-tools": "allowed_tools",
    "argument-hint": "argument_hint",
}


class SkillParseError(Exception):
    """Raised when a skill file cannot be parsed."""
    
    def __init__(self, message: str, file_path: Optional[Path] = None):
        self.file_path = file_path
        super().__init__(f"{message}" + (f" (file: {file_path})" if file_path else ""))


class SkillParser:
    """
    Parser for SKILL.md files across all supported platforms.
    
    Thread-safe and stateless - can be used as a singleton or instantiated per-use.
    
    Example:
        >>> parser = SkillParser()
        >>> skill = parser.parse_file(Path("skills/code-review/SKILL.md"))
        >>> print(skill.name, skill.description)
    """
    
    def __init__(self, default_platform: Platform = Platform.UNKNOWN):
        """
        Initialize the parser.
        
        Args:
            default_platform: Platform to use when auto-detection fails.
        """
        self._default_platform = default_platform
        logger.debug(
            "SkillParser initialized",
            extra={"default_platform": default_platform.value}
        )
    
    def parse_file(
        self,
        file_path: Path,
        *,
        platform: Optional[Platform] = None,
        encoding: str = "utf-8"
    ) -> Skill:
        """
        Parse a SKILL.md file into a Skill object.
        
        Args:
            file_path: Path to the SKILL.md file.
            platform: Override platform detection (optional).
            encoding: File encoding (default: utf-8).
            
        Returns:
            Parsed Skill object.
            
        Raises:
            SkillParseError: If the file cannot be read or parsed.
            FileNotFoundError: If the file does not exist.
        """
        file_path = Path(file_path).resolve()
        
        if not file_path.exists():
            logger.error("Skill file not found", extra={"path": str(file_path)})
            raise FileNotFoundError(f"Skill file not found: {file_path}")
        
        if not file_path.is_file():
            logger.error("Path is not a file", extra={"path": str(file_path)})
            raise SkillParseError("Path is not a file", file_path)
        
        try:
            content = file_path.read_text(encoding=encoding, errors="replace")
        except PermissionError as e:
            log_exception(logger, "Permission denied reading skill file", e, path=str(file_path))
            raise SkillParseError(f"Permission denied: {e}", file_path) from e
        except Exception as e:
            log_exception(logger, "Failed to read skill file", e, path=str(file_path))
            raise SkillParseError(f"Failed to read file: {e}", file_path) from e
        
        # Detect platform from path if not specified
        detected_platform = platform or Platform.from_path(file_path)
        if detected_platform == Platform.UNKNOWN:
            detected_platform = self._default_platform
        
        return self.parse_content(
            content,
            file_path=file_path,
            platform=detected_platform
        )
    
    def parse_content(
        self,
        content: str,
        *,
        file_path: Optional[Path] = None,
        platform: Platform = Platform.UNKNOWN
    ) -> Skill:
        """
        Parse SKILL.md content string into a Skill object.
        
        Args:
            content: Raw SKILL.md file content.
            file_path: Original file path (optional, for metadata).
            platform: Target platform for the skill.
            
        Returns:
            Parsed Skill object.
            
        Raises:
            SkillParseError: If the content cannot be parsed.
        """
        if not content or not content.strip():
            raise SkillParseError("Empty skill content", file_path)
        
        # Extract frontmatter and body
        frontmatter, body = self._extract_frontmatter(content, file_path)
        
        # Parse metadata
        metadata = self._parse_metadata(frontmatter, platform, file_path)
        
        # Get folder info
        folder_path = file_path.parent if file_path else Path(".")
        folder_info = self._scan_folder(folder_path)
        
        logger.debug(
            "Parsed skill successfully",
            extra={
                "name": metadata.name,
                "platform": platform.value,
                "content_length": len(body),
                "path": str(file_path) if file_path else None
            }
        )
        
        return Skill(
            metadata=metadata,
            content=body.strip(),
            file_path=file_path or Path("unknown"),
            folder_path=folder_path,
            folder_info=folder_info
        )
    
    def _extract_frontmatter(
        self,
        content: str,
        file_path: Optional[Path] = None
    ) -> tuple[dict[str, Any], str]:
        """
        Extract YAML frontmatter and markdown body from content.
        
        Args:
            content: Full SKILL.md content.
            file_path: Path for error messages.
            
        Returns:
            Tuple of (frontmatter dict, body string).
        """
        match = _FRONTMATTER_PATTERN.match(content.strip())
        
        if not match:
            # No frontmatter - entire content is body
            # Use folder name as skill name
            logger.warning(
                "Skill missing frontmatter, using defaults",
                extra={"path": str(file_path) if file_path else None}
            )
            
            folder_name = file_path.parent.name if file_path else "unknown-skill"
            return {"name": folder_name}, content
        
        frontmatter_str, body = match.groups()
        
        try:
            frontmatter = yaml.safe_load(frontmatter_str) or {}
            if not isinstance(frontmatter, dict):
                raise SkillParseError(
                    f"Frontmatter must be a YAML mapping, got {type(frontmatter).__name__}",
                    file_path
                )
            return frontmatter, body
            
        except yaml.YAMLError as e:
            log_exception(
                logger, "Failed to parse YAML frontmatter", e,
                path=str(file_path) if file_path else None,
                include_traceback=False
            )
            raise SkillParseError(f"Invalid YAML frontmatter: {e}", file_path) from e
    
    def _parse_metadata(
        self,
        frontmatter: dict[str, Any],
        platform: Platform,
        file_path: Optional[Path] = None
    ) -> SkillMetadata:
        """
        Parse frontmatter dict into SkillMetadata.
        
        Args:
            frontmatter: Parsed YAML frontmatter.
            platform: Target platform.
            file_path: Path for error messages.
            
        Returns:
            SkillMetadata instance.
        """
        # Required fields with fallbacks
        name = frontmatter.get("name")
        if not name:
            # Use folder name as fallback
            name = file_path.parent.name if file_path else "unknown-skill"
            logger.debug(
                "Using folder name as skill name",
                extra={"name": name, "path": str(file_path) if file_path else None}
            )
        
        # Validate name format
        name = str(name).lower().strip()
        if not re.match(r"^[a-z0-9][a-z0-9\-]*$", name):
            logger.warning(
                "Skill name contains invalid characters, sanitizing",
                extra={"original_name": name}
            )
            # Sanitize: replace invalid chars with hyphens
            name = re.sub(r"[^a-z0-9\-]", "-", name).strip("-")
            name = re.sub(r"-+", "-", name)  # Collapse multiple hyphens
        
        if len(name) > 64:
            logger.warning("Skill name too long, truncating", extra={"name": name})
            name = name[:64]
        
        description = frontmatter.get("description", "")
        if not description:
            # Use first paragraph of body as description
            logger.debug("No description in frontmatter", extra={"name": name})
        
        # Normalize field names
        normalized = {}
        for key, value in frontmatter.items():
            py_key = _FIELD_MAP.get(key, key.replace("-", "_"))
            
            # Convert boolean strings
            if key in _BOOL_FIELDS:
                if isinstance(value, str):
                    value = value.lower() in ("true", "1", "yes")
            
            normalized[py_key] = value
        
        # Build metadata object
        try:
            return SkillMetadata(
                name=name,
                description=str(description),
                platform=platform,
                disable_model_invocation=normalized.get("disable_model_invocation", False),
                user_invocable=normalized.get("user_invocable", True),
                allowed_tools=normalized.get("allowed_tools"),
                context=normalized.get("context"),
                agent=normalized.get("agent"),
                model=normalized.get("model"),
                argument_hint=normalized.get("argument_hint"),
                license=normalized.get("license"),
                raw_frontmatter=frontmatter
            )
        except Exception as e:
            log_exception(logger, "Failed to create skill metadata", e, name=name)
            raise SkillParseError(f"Invalid metadata: {e}", file_path) from e
    
    def _scan_folder(self, folder_path: Path) -> SkillFolderInfo:
        """
        Scan skill folder for additional resources.
        
        Args:
            folder_path: Path to the skill folder.
            
        Returns:
            SkillFolderInfo with detected resources.
        """
        if not folder_path.exists() or not folder_path.is_dir():
            return SkillFolderInfo()
        
        try:
            children = list(folder_path.iterdir())
            child_names = {c.name.lower() for c in children}
            
            # Detect standard directories
            has_scripts = "scripts" in child_names
            has_examples = "examples" in child_names
            has_references = "references" in child_names or "reference" in child_names
            has_assets = "assets" in child_names
            
            # List additional files (excluding SKILL.md)
            additional_files = tuple(
                c.name for c in children
                if c.is_file() and c.name.lower() != "skill.md"
            )
            
            return SkillFolderInfo(
                has_scripts=has_scripts,
                has_examples=has_examples,
                has_references=has_references,
                has_assets=has_assets,
                additional_files=additional_files
            )
            
        except PermissionError:
            logger.warning(
                "Cannot scan skill folder - permission denied",
                extra={"path": str(folder_path)}
            )
            return SkillFolderInfo()
        except Exception as e:
            log_exception(
                logger, "Error scanning skill folder", e,
                path=str(folder_path),
                include_traceback=False
            )
            return SkillFolderInfo()


# ═══════════════════════════════════════════════════════════════════════════════
# Convenience Functions
# ═══════════════════════════════════════════════════════════════════════════════

# Module-level parser instance for convenience
_default_parser: Optional[SkillParser] = None


def get_parser() -> SkillParser:
    """Get or create the default parser instance."""
    global _default_parser
    if _default_parser is None:
        _default_parser = SkillParser()
    return _default_parser


def parse_skill(file_path: Path, **kwargs) -> Skill:
    """
    Convenience function to parse a skill file.
    
    Args:
        file_path: Path to the SKILL.md file.
        **kwargs: Additional arguments passed to SkillParser.parse_file.
        
    Returns:
        Parsed Skill object.
    """
    return get_parser().parse_file(file_path, **kwargs)
