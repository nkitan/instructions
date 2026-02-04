"""
Unit tests for the skills parser module.
"""

import pytest
from pathlib import Path
from textwrap import dedent

from mcp_server.skills.parser import (
    SkillParser,
    Skill,
    SkillMetadata,
    Platform,
    SkillParseError,
)


class TestPlatformDetection:
    """Tests for platform auto-detection from file paths."""
    
    def test_claude_code_detection(self):
        """Detect Claude Code from path containing anthropics-skills."""
        path = Path("/home/user/skills-repos/anthropics-skills/skills/test/SKILL.md")
        assert Platform.from_path(path) == Platform.CLAUDE_CODE
    
    def test_antigravity_detection(self):
        """Detect Antigravity from google-antigravity path."""
        path = Path("/home/user/skills-repos/google-antigravity/skills/test/SKILL.md")
        assert Platform.from_path(path) == Platform.ANTIGRAVITY
    
    def test_copilot_detection(self):
        """Detect Copilot from awesome-copilot path."""
        path = Path("/home/user/skills-repos/awesome-copilot/skills/test/SKILL.md")
        assert Platform.from_path(path) == Platform.COPILOT
    
    def test_unknown_path(self):
        """Return UNKNOWN for unrecognized paths."""
        path = Path("/random/path/SKILL.md")
        assert Platform.from_path(path) == Platform.UNKNOWN
    
    def test_claude_workspace_path(self):
        """Detect Claude Code from .claude workspace path."""
        path = Path("/project/.claude/skills/test/SKILL.md")
        assert Platform.from_path(path) == Platform.CLAUDE_CODE


class TestSkillParser:
    """Tests for the SkillParser class."""
    
    @pytest.fixture
    def parser(self):
        return SkillParser()
    
    def test_parse_basic_skill(self, parser):
        """Parse a basic skill with name and description."""
        content = dedent("""
            ---
            name: test-skill
            description: A test skill for testing purposes
            ---
            
            # Test Skill
            
            This is the skill content.
        """).strip()
        
        skill = parser.parse_content(content, platform=Platform.CLAUDE_CODE)
        
        assert skill.name == "test-skill"
        assert skill.description == "A test skill for testing purposes"
        assert skill.platform == Platform.CLAUDE_CODE
        assert "This is the skill content" in skill.content
    
    def test_parse_with_claude_code_fields(self, parser):
        """Parse Claude Code specific frontmatter fields."""
        content = dedent("""
            ---
            name: advanced-skill
            description: Skill with advanced features
            disable-model-invocation: true
            user-invocable: false
            allowed-tools: Read,Write
            context: fork
            agent: task
            ---
            
            Instructions here.
        """).strip()
        
        skill = parser.parse_content(content, platform=Platform.CLAUDE_CODE)
        
        assert skill.metadata.disable_model_invocation is True
        assert skill.metadata.user_invocable is False
        assert skill.metadata.allowed_tools == "Read,Write"
        assert skill.metadata.context == "fork"
        assert skill.metadata.agent == "task"
    
    def test_parse_without_frontmatter(self, parser):
        """Parse content without YAML frontmatter."""
        content = "# Just Content\n\nNo frontmatter here."
        
        skill = parser.parse_content(content, platform=Platform.ANTIGRAVITY)
        
        # Should use folder name or default
        assert skill.name  # Should have some name
        assert skill.content == content  # Content should be the whole thing
    
    def test_parse_empty_content_raises(self, parser):
        """Empty content should raise SkillParseError."""
        with pytest.raises(SkillParseError):
            parser.parse_content("", platform=Platform.CLAUDE_CODE)
    
    def test_parse_whitespace_only_raises(self, parser):
        """Whitespace-only content should raise SkillParseError."""
        with pytest.raises(SkillParseError):
            parser.parse_content("   \n\t  ", platform=Platform.CLAUDE_CODE)
    
    def test_parse_invalid_yaml_raises(self, parser):
        """Invalid YAML frontmatter should raise SkillParseError."""
        content = dedent("""
            ---
            name: [invalid yaml
            description: missing bracket
            ---
            
            Content here.
        """).strip()
        
        with pytest.raises(SkillParseError):
            parser.parse_content(content, platform=Platform.CLAUDE_CODE)
    
    def test_name_sanitization(self, parser):
        """Skill names with invalid characters should be sanitized."""
        content = dedent("""
            ---
            name: Test Skill With Spaces!
            description: Test
            ---
            
            Content.
        """).strip()
        
        skill = parser.parse_content(content, platform=Platform.CLAUDE_CODE)
        
        # Name should be lowercase with hyphens
        assert " " not in skill.name
        assert skill.name.islower() or "-" in skill.name
    
    def test_name_truncation(self, parser):
        """Very long skill names should be truncated."""
        long_name = "a" * 100
        content = f"---\nname: {long_name}\ndescription: Test\n---\n\nContent."
        
        skill = parser.parse_content(content, platform=Platform.CLAUDE_CODE)
        
        assert len(skill.name) <= 64
    
    def test_preserve_raw_frontmatter(self, parser):
        """Raw frontmatter should be preserved for extension."""
        content = dedent("""
            ---
            name: custom-skill
            description: Test
            custom-field: custom-value
            ---
            
            Content.
        """).strip()
        
        skill = parser.parse_content(content, platform=Platform.CLAUDE_CODE)
        
        assert "custom-field" in skill.metadata.raw_frontmatter
        assert skill.metadata.raw_frontmatter["custom-field"] == "custom-value"
    
    def test_content_hash_computation(self, parser):
        """Content hash should be computed correctly."""
        content = dedent("""
            ---
            name: hash-test
            description: Test
            ---
            
            Unique content here.
        """).strip()
        
        skill = parser.parse_content(content, platform=Platform.CLAUDE_CODE)
        
        # Hash should be 16 characters
        assert len(skill.content_hash) == 16
        # Hash should be consistent
        skill2 = parser.parse_content(content, platform=Platform.CLAUDE_CODE)
        assert skill.content_hash == skill2.content_hash
    
    def test_different_content_different_hash(self, parser):
        """Different content should produce different hashes."""
        content1 = "---\nname: skill1\ndescription: Test\n---\n\nContent 1"
        content2 = "---\nname: skill2\ndescription: Test\n---\n\nContent 2"
        
        skill1 = parser.parse_content(content1, platform=Platform.CLAUDE_CODE)
        skill2 = parser.parse_content(content2, platform=Platform.CLAUDE_CODE)
        
        assert skill1.content_hash != skill2.content_hash


class TestSkillMetadata:
    """Tests for SkillMetadata dataclass."""
    
    def test_immutability(self):
        """SkillMetadata should be immutable (frozen)."""
        metadata = SkillMetadata(
            name="test",
            description="Test",
            platform=Platform.CLAUDE_CODE
        )
        
        with pytest.raises(AttributeError):
            metadata.name = "changed"
    
    def test_default_values(self):
        """Default values should be set correctly."""
        metadata = SkillMetadata(
            name="test",
            description="Test",
            platform=Platform.CLAUDE_CODE
        )
        
        assert metadata.disable_model_invocation is False
        assert metadata.user_invocable is True
        assert metadata.allowed_tools is None
        assert metadata.context is None


class TestEdgeCases:
    """Edge case tests for robustness."""
    
    @pytest.fixture
    def parser(self):
        return SkillParser()
    
    def test_frontmatter_with_multiline_description(self, parser):
        """Handle multiline description in frontmatter."""
        content = dedent("""
            ---
            name: multiline-desc
            description: |
              This is a multiline
              description with
              multiple lines.
            ---
            
            Content.
        """).strip()
        
        skill = parser.parse_content(content, platform=Platform.CLAUDE_CODE)
        
        assert "multiline" in skill.description.lower()
    
    def test_unicode_content(self, parser):
        """Handle unicode characters in content."""
        content = dedent("""
            ---
            name: unicode-skill
            description: Skill with émojis 🚀
            ---
            
            Content with 日本語 and more 😊
        """).strip()
        
        skill = parser.parse_content(content, platform=Platform.CLAUDE_CODE)
        
        assert "🚀" in skill.description
        assert "日本語" in skill.content
    
    def test_content_with_yaml_like_strings(self, parser):
        """Handle content that looks like YAML."""
        content = dedent("""
            ---
            name: yaml-content
            description: Test
            ---
            
            Here's some content:
            
            ```yaml
            ---
            another: yaml
            document: here
            ---
            ```
        """).strip()
        
        skill = parser.parse_content(content, platform=Platform.CLAUDE_CODE)
        
        # Should not get confused by YAML in content
        assert skill.name == "yaml-content"
        assert "another: yaml" in skill.content
    
    def test_very_large_content(self, parser):
        """Handle very large skill content."""
        large_content = "x" * 100000
        content = f"---\nname: large-skill\ndescription: Test\n---\n\n{large_content}"
        
        skill = parser.parse_content(content, platform=Platform.CLAUDE_CODE)
        
        assert len(skill.content) >= 100000
    
    def test_special_characters_in_name(self, parser):
        """Handle special characters in skill name."""
        content = dedent("""
            ---
            name: skill@#$%^&*()
            description: Test
            ---
            
            Content.
        """).strip()
        
        skill = parser.parse_content(content, platform=Platform.CLAUDE_CODE)
        
        # Name should be sanitized
        assert "@" not in skill.name
        assert "#" not in skill.name


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
