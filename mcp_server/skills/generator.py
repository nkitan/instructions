"""
Skill generator using Ollama LLM for creating new skills.

Generates skills based on user descriptions with context from
platform documentation and existing skills as examples.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import httpx

from mcp_server.logging_config import get_logger, log_exception
from mcp_server.skills.parser import Platform, Skill, SkillParser

logger = get_logger(__name__)


# ═══════════════════════════════════════════════════════════════════════════════
# Configuration
# ═══════════════════════════════════════════════════════════════════════════════

OLLAMA_URL: str = os.getenv("OLLAMA_URL", "http://localhost:11434")
OLLAMA_MODEL: str = os.getenv("OLLAMA_MODEL", "deepseek-r1:8b")
OLLAMA_TIMEOUT: int = int(os.getenv("OLLAMA_TIMEOUT", 120))

SKILLS_DOCS_DIR = Path(__file__).parent.parent.parent / "skills-docs"


# ═══════════════════════════════════════════════════════════════════════════════
# Types
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass(slots=True)
class GeneratedSkill:
    """Result of skill generation."""
    name: str
    description: str
    content: str
    platform: str
    success: bool = True
    error: Optional[str] = None


@dataclass(slots=True)
class OllamaResponse:
    """Response from Ollama API."""
    success: bool
    content: str
    model: str
    error: Optional[str] = None


# ═══════════════════════════════════════════════════════════════════════════════
# Platform Documentation
# ═══════════════════════════════════════════════════════════════════════════════

_docs_cache: dict[str, str] = {}


def _load_platform_doc(platform: Platform) -> str:
    """
    Load documentation for a platform from skills-docs.
    
    Args:
        platform: Target platform.
        
    Returns:
        Documentation content or empty string if not found.
    """
    platform_key = platform.value
    
    if platform_key in _docs_cache:
        return _docs_cache[platform_key]
    
    # Map platform to doc file
    doc_files = {
        Platform.CLAUDE_CODE: "claude-code.md",
        Platform.ANTIGRAVITY: "antigravity.md",
        Platform.COPILOT: "copilot.md",
        Platform.GEMINI_CLI: "gemini-cli.md",
    }
    
    filename = doc_files.get(platform)
    if not filename:
        return ""
    
    doc_path = SKILLS_DOCS_DIR / filename
    
    if not doc_path.exists():
        logger.warning(f"Platform documentation not found: {doc_path}")
        return ""
    
    try:
        content = doc_path.read_text(encoding="utf-8")
        
        # Cache it
        _docs_cache[platform_key] = content
        logger.debug(f"Loaded platform documentation for {platform_key}")
        
        return content
        
    except Exception as e:
        log_exception(logger, "Failed to load platform doc", e, platform=platform_key)
        return ""


def _get_platform_summary(platform: Platform) -> str:
    """Get a concise summary of platform skill requirements."""
    
    summaries = {
        Platform.CLAUDE_CODE: """
Claude Code Skills:
- Place in: .claude/skills/<skill-name>/SKILL.md
- Frontmatter fields: name, description, disable-model-invocation, user-invocable, allowed-tools, context, agent, model
- Content: Markdown instructions for Claude to follow
- Can use $ARGUMENTS for parameter substitution
- context: fork runs skill in subagent
""",
        Platform.ANTIGRAVITY: """
Antigravity Skills:
- Place in: .agent/skills/<skill-name>/SKILL.md or ~/.gemini/antigravity/global_skills/
- Frontmatter fields: name, description
- Content: Detailed instructions in markdown
- Optional folders: scripts/, examples/, resources/
""",
        Platform.COPILOT: """
GitHub Copilot Skills:
- Place in: .github/skills/<skill-name>/SKILL.md (recommended) or ~/.copilot/skills/
- Frontmatter fields: name (required, max 64 chars), description (required, max 1024 chars)
- Content: Instructions, guidelines, examples
- Works across VS Code, CLI, and coding agent
""",
        Platform.GEMINI_CLI: """
Gemini CLI Skills:
- Place in: .gemini/skills/<skill-name>/SKILL.md or ~/.gemini/skills/
- Frontmatter fields: name (lowercase, alphanumeric, dashes), description
- Conventions: scripts/ for executables, references/ for docs, assets/ for templates
- Activated via activate_skill tool when relevant
""",
    }
    
    return summaries.get(platform, "")


# ═══════════════════════════════════════════════════════════════════════════════
# Ollama Client
# ═══════════════════════════════════════════════════════════════════════════════

async def _check_ollama_available() -> bool:
    """Check if Ollama is available and the model is loaded."""
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.get(f"{OLLAMA_URL}/api/tags")
            
            if response.status_code != 200:
                return False
            
            data = response.json()
            models = [m.get("name", "") for m in data.get("models", [])]
            
            # Check if our model is available
            model_base = OLLAMA_MODEL.split(":")[0]
            available = any(model_base in m for m in models)
            
            if not available:
                logger.warning(
                    f"Ollama model '{OLLAMA_MODEL}' not found. Available: {models[:5]}"
                )
            
            return available
            
    except Exception as e:
        log_exception(logger, "Ollama availability check failed", e, include_traceback=False)
        return False


def check_ollama_sync() -> bool:
    """Synchronous check for Ollama availability."""
    try:
        with httpx.Client(timeout=5.0) as client:
            response = client.get(f"{OLLAMA_URL}/api/tags")
            return response.status_code == 200
    except Exception:
        return False


async def _generate_with_ollama(
    prompt: str,
    *,
    system: Optional[str] = None,
    temperature: float = 0.7,
    max_tokens: int = 4096
) -> OllamaResponse:
    """
    Generate text using Ollama API.
    
    Args:
        prompt: User prompt.
        system: Optional system message.
        temperature: Sampling temperature (0.0-1.0).
        max_tokens: Maximum tokens to generate.
        
    Returns:
        OllamaResponse with generated content.
    """
    try:
        async with httpx.AsyncClient(timeout=OLLAMA_TIMEOUT) as client:
            payload = {
                "model": OLLAMA_MODEL,
                "prompt": prompt,
                "stream": False,
                "options": {
                    "temperature": temperature,
                    "num_predict": max_tokens,
                }
            }
            
            if system:
                payload["system"] = system
            
            logger.debug(
                "Sending request to Ollama",
                extra={"model": OLLAMA_MODEL, "prompt_length": len(prompt)}
            )
            
            response = await client.post(
                f"{OLLAMA_URL}/api/generate",
                json=payload
            )
            
            if response.status_code != 200:
                error_text = response.text[:500]
                logger.error(f"Ollama API error: {response.status_code} - {error_text}")
                return OllamaResponse(
                    success=False,
                    content="",
                    model=OLLAMA_MODEL,
                    error=f"API error: {response.status_code}"
                )
            
            data = response.json()
            content = data.get("response", "")
            
            logger.debug(
                "Ollama response received",
                extra={"response_length": len(content)}
            )
            
            return OllamaResponse(
                success=True,
                content=content,
                model=data.get("model", OLLAMA_MODEL)
            )
            
    except httpx.TimeoutException:
        logger.error("Ollama request timed out", extra={"timeout": OLLAMA_TIMEOUT})
        return OllamaResponse(
            success=False,
            content="",
            model=OLLAMA_MODEL,
            error="Request timed out"
        )
    except Exception as e:
        log_exception(logger, "Ollama generation failed", e)
        return OllamaResponse(
            success=False,
            content="",
            model=OLLAMA_MODEL,
            error=str(e)
        )


def _generate_sync(prompt: str, system: Optional[str] = None) -> OllamaResponse:
    """Synchronous wrapper for Ollama generation."""
    try:
        with httpx.Client(timeout=OLLAMA_TIMEOUT) as client:
            payload = {
                "model": OLLAMA_MODEL,
                "prompt": prompt,
                "stream": False,
                "options": {
                    "temperature": 0.7,
                    "num_predict": 4096,
                }
            }
            
            if system:
                payload["system"] = system
            
            response = client.post(f"{OLLAMA_URL}/api/generate", json=payload)
            
            if response.status_code != 200:
                return OllamaResponse(
                    success=False, content="", model=OLLAMA_MODEL,
                    error=f"API error: {response.status_code}"
                )
            
            data = response.json()
            return OllamaResponse(
                success=True,
                content=data.get("response", ""),
                model=data.get("model", OLLAMA_MODEL)
            )
            
    except Exception as e:
        return OllamaResponse(
            success=False, content="", model=OLLAMA_MODEL, error=str(e)
        )


# ═══════════════════════════════════════════════════════════════════════════════
# Skill Generation
# ═══════════════════════════════════════════════════════════════════════════════

SYSTEM_PROMPT = """You are an expert at creating AI agent skills. You create well-structured, useful skills for AI coding assistants.

When generating a skill, you MUST output it in the exact SKILL.md format with YAML frontmatter and markdown content.

Your output should be ONLY the skill file content, starting with '---' for the frontmatter."""


def _build_generation_prompt(
    description: str,
    platform: Platform,
    *,
    example_skills: Optional[list[str]] = None
) -> str:
    """Build the prompt for skill generation."""
    
    platform_summary = _get_platform_summary(platform)
    
    # Start with platform context
    prompt_parts = [
        f"# Create a Skill for {platform.value}",
        "",
        "## Platform Requirements",
        platform_summary,
        "",
        "## Task",
        f"Create a skill based on this description:",
        f'"{description}"',
        "",
    ]
    
    # Add example skills if provided
    if example_skills:
        prompt_parts.extend([
            "## Example Skills for Reference",
            "",
        ])
        for i, example in enumerate(example_skills[:2], 1):
            prompt_parts.extend([
                f"### Example {i}",
                "```markdown",
                example[:2000],  # Limit example size
                "```",
                "",
            ])
    
    # Add output instructions
    prompt_parts.extend([
        "## Output Format",
        "Generate ONLY the SKILL.md file content. Start with the YAML frontmatter (---), include name and description fields, then provide detailed markdown instructions.",
        "",
        "Requirements:",
        "- name: lowercase with hyphens, max 64 characters",
        "- description: clear, specific, helps the agent know when to use this skill",
        "- content: step-by-step instructions, best practices, examples",
        "",
        "Generate the skill now:",
    ])
    
    return "\n".join(prompt_parts)


def _extract_skill_from_response(content: str) -> Optional[str]:
    """Extract SKILL.md content from LLM response."""
    
    # Try to extract from markdown code block first
    code_block_pattern = re.compile(
        r"```(?:markdown|md)?\s*\n(---.*?```|---.*?)(?:```|$)",
        re.DOTALL
    )
    match = code_block_pattern.search(content)
    if match:
        skill_content = match.group(1)
        # Remove trailing ``` if present
        skill_content = skill_content.rstrip("`").strip()
        return skill_content
    
    # Try to find frontmatter directly
    frontmatter_pattern = re.compile(
        r"(---\s*\n.*?\n---\s*\n.*)",
        re.DOTALL
    )
    match = frontmatter_pattern.search(content)
    if match:
        return match.group(1).strip()
    
    # If response starts with ---, it's probably the skill
    content = content.strip()
    if content.startswith("---"):
        return content
    
    logger.warning("Could not extract skill content from response")
    return None


class SkillGenerator:
    """
    Generator for creating new skills using LLM.
    
    Uses Ollama with deepseek-r1 by default, with context from
    platform documentation and similar existing skills.
    
    Example:
        >>> generator = SkillGenerator()
        >>> skill = await generator.generate(
        ...     "A skill for reviewing Python code with security focus",
        ...     platform="claude-code"
        ... )
        >>> print(skill.content)
    """
    
    def __init__(
        self,
        ollama_url: Optional[str] = None,
        ollama_model: Optional[str] = None
    ):
        """
        Initialize the generator.
        
        Args:
            ollama_url: Ollama API URL (defaults to OLLAMA_URL env var).
            ollama_model: Model to use (defaults to OLLAMA_MODEL env var).
        """
        self.ollama_url = ollama_url or OLLAMA_URL
        self.ollama_model = ollama_model or OLLAMA_MODEL
        self._parser = SkillParser()
        
        logger.info(
            "SkillGenerator initialized",
            extra={"url": self.ollama_url, "model": self.ollama_model}
        )
    
    def is_available(self) -> bool:
        """Check if the generator is available (Ollama running)."""
        return check_ollama_sync()
    
    async def generate(
        self,
        description: str,
        *,
        platform: str = "claude-code",
        example_skills: Optional[list[str]] = None,
        validate: bool = True
    ) -> GeneratedSkill:
        """
        Generate a new skill from description.
        
        Args:
            description: What the skill should do.
            platform: Target platform (claude-code, antigravity, copilot, gemini-cli).
            example_skills: Optional list of example skill contents for context.
            validate: Whether to validate the generated skill.
            
        Returns:
            GeneratedSkill with the generated content.
        """
        if not description or not description.strip():
            return GeneratedSkill(
                name="",
                description="",
                content="",
                platform=platform,
                success=False,
                error="Description is required"
            )
        
        # Parse platform
        try:
            target_platform = Platform(platform.lower())
        except ValueError:
            target_platform = Platform.CLAUDE_CODE
            logger.warning(f"Unknown platform '{platform}', defaulting to claude-code")
        
        # Build prompt
        prompt = _build_generation_prompt(
            description,
            target_platform,
            example_skills=example_skills
        )
        
        # Generate
        logger.info(
            "Generating skill",
            extra={"description": description[:100], "platform": platform}
        )
        
        response = await _generate_with_ollama(prompt, system=SYSTEM_PROMPT)
        
        if not response.success:
            return GeneratedSkill(
                name="",
                description=description,
                content="",
                platform=platform,
                success=False,
                error=response.error or "Generation failed"
            )
        
        # Extract skill content
        skill_content = _extract_skill_from_response(response.content)
        
        if not skill_content:
            return GeneratedSkill(
                name="",
                description=description,
                content=response.content,  # Return raw for debugging
                platform=platform,
                success=False,
                error="Failed to extract skill from response"
            )
        
        # Validate if requested
        if validate:
            try:
                parsed = self._parser.parse_content(
                    skill_content,
                    platform=target_platform
                )
                
                return GeneratedSkill(
                    name=parsed.name,
                    description=parsed.description,
                    content=skill_content,
                    platform=platform,
                    success=True
                )
                
            except Exception as e:
                log_exception(logger, "Generated skill validation failed", e)
                return GeneratedSkill(
                    name="",
                    description=description,
                    content=skill_content,
                    platform=platform,
                    success=False,
                    error=f"Validation failed: {e}"
                )
        
        return GeneratedSkill(
            name="generated-skill",
            description=description,
            content=skill_content,
            platform=platform,
            success=True
        )
    
    def generate_sync(
        self,
        description: str,
        *,
        platform: str = "claude-code"
    ) -> GeneratedSkill:
        """Synchronous skill generation."""
        import asyncio
        return asyncio.get_event_loop().run_until_complete(
            self.generate(description, platform=platform)
        )


# ═══════════════════════════════════════════════════════════════════════════════
# Skill Conversion
# ═══════════════════════════════════════════════════════════════════════════════

async def convert_skill(
    skill_content: str,
    *,
    source_platform: str,
    target_platform: str
) -> GeneratedSkill:
    """
    Convert a skill from one platform to another.
    
    Args:
        skill_content: Original skill SKILL.md content.
        source_platform: Source platform name.
        target_platform: Target platform name.
        
    Returns:
        GeneratedSkill with converted content.
    """
    if source_platform.lower() == target_platform.lower():
        return GeneratedSkill(
            name="",
            description="",
            content=skill_content,
            platform=target_platform,
            success=True
        )
    
    try:
        target = Platform(target_platform.lower())
    except ValueError:
        return GeneratedSkill(
            name="",
            description="",
            content="",
            platform=target_platform,
            success=False,
            error=f"Unknown target platform: {target_platform}"
        )
    
    prompt = f"""Convert this skill from {source_platform} to {target_platform} format.

## Source Skill ({source_platform}):
```markdown
{skill_content}
```

## Target Platform Requirements:
{_get_platform_summary(target)}

## Instructions:
1. Keep the same functionality and instructions
2. Adapt the frontmatter fields to match the target platform
3. Update any platform-specific references
4. Output ONLY the converted SKILL.md content

Generate the converted skill:
"""
    
    response = await _generate_with_ollama(prompt, system=SYSTEM_PROMPT)
    
    if not response.success:
        return GeneratedSkill(
            name="",
            description="",
            content="",
            platform=target_platform,
            success=False,
            error=response.error
        )
    
    converted = _extract_skill_from_response(response.content)
    
    if not converted:
        return GeneratedSkill(
            name="",
            description="",
            content=response.content,
            platform=target_platform,
            success=False,
            error="Failed to extract converted skill"
        )
    
    return GeneratedSkill(
        name="",
        description="",
        content=converted,
        platform=target_platform,
        success=True
    )


# ═══════════════════════════════════════════════════════════════════════════════
# Module Convenience
# ═══════════════════════════════════════════════════════════════════════════════

_default_generator: Optional[SkillGenerator] = None


def get_generator() -> SkillGenerator:
    """Get or create the default generator instance."""
    global _default_generator
    if _default_generator is None:
        _default_generator = SkillGenerator()
    return _default_generator


async def generate_skill(description: str, platform: str = "claude-code") -> GeneratedSkill:
    """Convenience function to generate a skill."""
    return await get_generator().generate(description, platform=platform)
