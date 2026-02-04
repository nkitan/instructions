"""
WAF-like Exception Rules Module

Provides granular control over request filtering and validation for the MCP server.
Similar to Web Application Firewall (WAF) rules, this module allows:
- Whitelisting/blacklisting libraries and skills
- Rate limiting and request validation
- Request sanitization
- Exception rules for specific use cases
"""

from typing import List, Optional, Set, Dict, Callable
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
import json
import re
from mcp_server.logging_config import get_logger

logger = get_logger(__name__)


class RuleAction(Enum):
    """Actions for WAF rules."""
    ALLOW = "allow"
    DENY = "deny"
    BLOCK = "block"
    WARN = "warn"


class RuleType(Enum):
    """Types of WAF rules."""
    WHITELIST = "whitelist"
    BLACKLIST = "blacklist"
    PATTERN = "pattern"
    CUSTOM = "custom"
    EXCEPTION = "exception"


@dataclass
class WAFRule:
    """A single WAF rule."""
    rule_id: str
    rule_type: RuleType
    action: RuleAction
    target: str  # e.g., 'library', 'skill', 'query'
    pattern: Optional[str] = None  # regex pattern or exact match
    condition: Optional[Callable] = None  # custom condition function
    priority: int = 100  # lower priority = higher precedence
    enabled: bool = True
    description: str = ""
    metadata: Dict = field(default_factory=dict)
    
    def matches(self, value: str) -> bool:
        """Check if this rule matches the given value."""
        if not self.enabled:
            return False
        
        if self.pattern:
            try:
                return bool(re.match(self.pattern, value))
            except Exception as e:
                logger.warning(f"Pattern matching failed for rule {self.rule_id}: {e}")
                return False
        
        if self.condition:
            try:
                return self.condition(value)
            except Exception as e:
                logger.warning(f"Condition check failed for rule {self.rule_id}: {e}")
                return False
        
        return False


@dataclass
class ValidationResult:
    """Result of WAF validation."""
    allowed: bool
    rule_id: Optional[str] = None
    action: Optional[RuleAction] = None
    message: str = ""
    warnings: List[str] = field(default_factory=list)


class WAFRuleSet:
    """Manages a collection of WAF rules."""
    
    def __init__(self, name: str = "default"):
        self.name = name
        self.rules: Dict[str, WAFRule] = {}
        self._load_default_rules()
    
    def add_rule(self, rule: WAFRule) -> None:
        """Add a rule to the rule set."""
        if rule.rule_id in self.rules:
            logger.warning(f"Rule {rule.rule_id} already exists, overwriting")
        self.rules[rule.rule_id] = rule
    
    def remove_rule(self, rule_id: str) -> bool:
        """Remove a rule by ID."""
        if rule_id in self.rules:
            del self.rules[rule_id]
            logger.info(f"Removed rule: {rule_id}")
            return True
        return False
    
    def enable_rule(self, rule_id: str) -> bool:
        """Enable a rule."""
        if rule_id in self.rules:
            self.rules[rule_id].enabled = True
            return True
        return False
    
    def disable_rule(self, rule_id: str) -> bool:
        """Disable a rule."""
        if rule_id in self.rules:
            self.rules[rule_id].enabled = False
            return True
        return False
    
    def validate(self, value: str, target: str = "query") -> ValidationResult:
        """
        Validate a value against the rule set.
        
        Returns ValidationResult with allowed status and matched rule info.
        """
        warnings = []
        
        # Sort rules by priority (lower = higher precedence)
        sorted_rules = sorted(
            [r for r in self.rules.values() if r.target == target or r.target == "*"],
            key=lambda x: x.priority
        )
        
        for rule in sorted_rules:
            if rule.matches(value):
                if rule.action == RuleAction.ALLOW:
                    return ValidationResult(
                        allowed=True,
                        rule_id=rule.rule_id,
                        action=rule.action,
                        message=f"Request allowed by rule: {rule.rule_id}",
                        warnings=warnings
                    )
                elif rule.action == RuleAction.DENY:
                    return ValidationResult(
                        allowed=False,
                        rule_id=rule.rule_id,
                        action=rule.action,
                        message=f"Request denied by rule: {rule.rule_id} ({rule.description})",
                        warnings=warnings
                    )
                elif rule.action == RuleAction.BLOCK:
                    return ValidationResult(
                        allowed=False,
                        rule_id=rule.rule_id,
                        action=rule.action,
                        message=f"Request blocked by rule: {rule.rule_id} ({rule.description})",
                        warnings=warnings
                    )
                elif rule.action == RuleAction.WARN:
                    warnings.append(f"Rule {rule.rule_id}: {rule.description}")
        
        # Default allow if no rules matched
        return ValidationResult(
            allowed=True,
            message="No rules matched, default allow",
            warnings=warnings
        )
    
    def _load_default_rules(self) -> None:
        """Load default WAF rules."""
        # Whitelist legitimate libraries
        legitimate_libraries = [
            "nextjs", "fastapi", "prisma", "supabase", "anthropic",
            "drizzle", "astro", "angular", "svelte", "react",
            "aicore", "ai-sdk", "aporia", "activepieces"
        ]
        
        for lib in legitimate_libraries:
            self.add_rule(WAFRule(
                rule_id=f"whitelist_lib_{lib}",
                rule_type=RuleType.WHITELIST,
                action=RuleAction.ALLOW,
                target="library",
                pattern=f"^{re.escape(lib)}$",
                priority=10,
                description=f"Allow access to {lib} library"
            ))
        
        # Whitelist legitimate platforms
        legitimate_platforms = [
            "claude-code", "antigravity", "copilot", "gemini-cli"
        ]
        
        for platform in legitimate_platforms:
            self.add_rule(WAFRule(
                rule_id=f"whitelist_platform_{platform}",
                rule_type=RuleType.WHITELIST,
                action=RuleAction.ALLOW,
                target="platform",
                pattern=f"^{re.escape(platform)}$",
                priority=10,
                description=f"Allow access to {platform} platform"
            ))
        
        # Block suspicious patterns in search queries
        self.add_rule(WAFRule(
            rule_id="block_sql_injection",
            rule_type=RuleType.PATTERN,
            action=RuleAction.DENY,
            target="query",
            pattern=r"(?i)(union|select|insert|update|delete|drop|exec|execute|script|<|>|--|;)",
            priority=20,
            description="Block potential SQL injection patterns"
        ))
        
        # Block excessive special characters
        self.add_rule(WAFRule(
            rule_id="block_excessive_special_chars",
            rule_type=RuleType.PATTERN,
            action=RuleAction.WARN,
            target="query",
            pattern=r"([!@#$%^&*()_+=\[\]{};:'\",.<>?/\\~`]){5,}",
            priority=30,
            description="Warn on excessive special characters"
        ))
        
        # Allow standard searches with alphanumeric, spaces, and common symbols
        self.add_rule(WAFRule(
            rule_id="allow_standard_search",
            rule_type=RuleType.PATTERN,
            action=RuleAction.ALLOW,
            target="query",
            pattern=r"^[a-zA-Z0-9\s\-_\.\(\)\[\]]{1,500}$",
            priority=50,
            description="Allow standard search queries"
        ))


class RequestValidator:
    """Validates incoming requests against WAF rules."""
    
    def __init__(self, rule_set: Optional[WAFRuleSet] = None):
        self.rule_set = rule_set or WAFRuleSet()
        self.request_history: List[Dict] = []
        self.max_query_length = 1000
        self.max_library_name_length = 100
    
    def validate_library_name(self, library_name: str) -> ValidationResult:
        """Validate a library name."""
        # Length check
        if len(library_name) > self.max_library_name_length:
            return ValidationResult(
                allowed=False,
                message=f"Library name exceeds max length {self.max_library_name_length}"
            )
        
        # Sanitize: only alphanumeric, dash, underscore
        if not re.match(r"^[a-zA-Z0-9\-_]+$", library_name):
            return ValidationResult(
                allowed=False,
                message="Library name contains invalid characters"
            )
        
        # Check WAF rules
        return self.rule_set.validate(library_name, target="library")
    
    def validate_search_query(self, query: str) -> ValidationResult:
        """Validate a search query."""
        # Length check
        if len(query) > self.max_query_length:
            return ValidationResult(
                allowed=False,
                message=f"Query exceeds max length {self.max_query_length}"
            )
        
        # Whitespace normalization check
        if not query or len(query.strip()) < 2:
            return ValidationResult(
                allowed=False,
                message="Query is empty or too short"
            )
        
        # Check WAF rules
        return self.rule_set.validate(query, target="query")
    
    def validate_platform(self, platform: str) -> ValidationResult:
        """Validate a platform name."""
        if len(platform) > 50:
            return ValidationResult(
                allowed=False,
                message="Platform name exceeds max length"
            )
        
        if not re.match(r"^[a-zA-Z0-9\-_]+$", platform):
            return ValidationResult(
                allowed=False,
                message="Platform name contains invalid characters"
            )
        
        return self.rule_set.validate(platform, target="platform")
    
    def log_request(self, library: str, query: str, result: bool) -> None:
        """Log a request for auditing."""
        self.request_history.append({
            "library": library,
            "query": query[:100],  # Truncate for logging
            "allowed": result
        })
        
        # Keep history size bounded
        if len(self.request_history) > 1000:
            self.request_history = self.request_history[-500:]


# Global validator instance
_VALIDATOR: Optional[RequestValidator] = None


def get_validator() -> RequestValidator:
    """Get or create the global request validator."""
    global _VALIDATOR
    if _VALIDATOR is None:
        _VALIDATOR = RequestValidator()
    return _VALIDATOR


def validate_request(library_name: str, query: str) -> ValidationResult:
    """
    Validate a complete request.
    
    Checks both library name and query against WAF rules.
    Returns ValidationResult with combined validation state.
    """
    validator = get_validator()
    
    lib_result = validator.validate_library_name(library_name)
    if not lib_result.allowed:
        return lib_result
    
    query_result = validator.validate_search_query(query)
    if not query_result.allowed:
        return query_result
    
    # Combine warnings
    combined_warnings = lib_result.warnings + query_result.warnings
    
    return ValidationResult(
        allowed=True,
        message="Request passed all validations",
        warnings=combined_warnings
    )


def load_rules_from_file(filepath: Path) -> WAFRuleSet:
    """Load WAF rules from a JSON configuration file."""
    try:
        with open(filepath, 'r') as f:
            config = json.load(f)
        
        rule_set = WAFRuleSet(name=config.get("name", "loaded"))
        
        for rule_data in config.get("rules", []):
            rule = WAFRule(
                rule_id=rule_data["rule_id"],
                rule_type=RuleType[rule_data["rule_type"].upper()],
                action=RuleAction[rule_data["action"].upper()],
                target=rule_data["target"],
                pattern=rule_data.get("pattern"),
                priority=rule_data.get("priority", 100),
                enabled=rule_data.get("enabled", True),
                description=rule_data.get("description", "")
            )
            rule_set.add_rule(rule)
        
        logger.info(f"Loaded {len(rule_set.rules)} rules from {filepath}")
        return rule_set
    
    except Exception as e:
        logger.error(f"Failed to load rules from {filepath}: {e}")
        raise


def save_rules_to_file(rule_set: WAFRuleSet, filepath: Path) -> None:
    """Save WAF rules to a JSON configuration file."""
    try:
        rules_data = []
        for rule in rule_set.rules.values():
            rules_data.append({
                "rule_id": rule.rule_id,
                "rule_type": rule.rule_type.name,
                "action": rule.action.name,
                "target": rule.target,
                "pattern": rule.pattern,
                "priority": rule.priority,
                "enabled": rule.enabled,
                "description": rule.description
            })
        
        config = {
            "name": rule_set.name,
            "rules": rules_data
        }
        
        filepath.parent.mkdir(parents=True, exist_ok=True)
        with open(filepath, 'w') as f:
            json.dump(config, f, indent=2)
        
        logger.info(f"Saved {len(rule_set.rules)} rules to {filepath}")
    
    except Exception as e:
        logger.error(f"Failed to save rules to {filepath}: {e}")
        raise
