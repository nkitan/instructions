"""
Centralized logging configuration for the MCP server.

Provides structured logging with configurable levels, file output,
and JSON formatting for production environments.
"""

import logging
import os
import sys
from datetime import datetime
from logging.handlers import RotatingFileHandler, TimedRotatingFileHandler
from pathlib import Path
from typing import Literal, Optional

# Type alias for log levels
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]

# ═══════════════════════════════════════════════════════════════════════════════
# Configuration from environment
# ═══════════════════════════════════════════════════════════════════════════════

LOG_LEVEL: LogLevel = os.getenv("LOG_LEVEL", "INFO").upper()  # type: ignore
LOG_DIR: Path = Path(os.getenv("LOG_DIR", Path(__file__).parent / "logs"))
LOG_FORMAT: str = os.getenv(
    "LOG_FORMAT",
    "%(asctime)s | %(levelname)-8s | %(name)s:%(funcName)s:%(lineno)d | %(message)s"
)
LOG_DATE_FORMAT: str = "%Y-%m-%d %H:%M:%S"
LOG_MAX_BYTES: int = int(os.getenv("LOG_MAX_BYTES", 10 * 1024 * 1024))  # 10MB
LOG_BACKUP_COUNT: int = int(os.getenv("LOG_BACKUP_COUNT", 5))
LOG_TO_FILE: bool = os.getenv("LOG_TO_FILE", "true").lower() == "true"
LOG_TO_CONSOLE: bool = os.getenv("LOG_TO_CONSOLE", "true").lower() == "true"
LOG_JSON: bool = os.getenv("LOG_JSON", "false").lower() == "true"


# ═══════════════════════════════════════════════════════════════════════════════
# Custom JSON Formatter
# ═══════════════════════════════════════════════════════════════════════════════

class JSONFormatter(logging.Formatter):
    """JSON formatter for structured logging in production."""
    
    def format(self, record: logging.LogRecord) -> str:
        import json
        
        log_obj = {
            "timestamp": datetime.utcnow().isoformat() + "Z",
            "level": record.levelname,
            "logger": record.name,
            "function": record.funcName,
            "line": record.lineno,
            "message": record.getMessage(),
        }
        
        # Include exception info if present
        if record.exc_info:
            log_obj["exception"] = self.formatException(record.exc_info)
        
        # Include extra fields if present
        extra_fields = {
            key: value 
            for key, value in record.__dict__.items() 
            if key not in {
                "name", "msg", "args", "created", "filename", "funcName",
                "levelname", "levelno", "lineno", "module", "msecs",
                "pathname", "process", "processName", "relativeCreated",
                "stack_info", "exc_info", "exc_text", "thread", "threadName",
                "message", "asctime"
            }
        }
        if extra_fields:
            log_obj["extra"] = extra_fields
        
        return json.dumps(log_obj, default=str)


# ═══════════════════════════════════════════════════════════════════════════════
# Logger Factory
# ═══════════════════════════════════════════════════════════════════════════════

_loggers: dict[str, logging.Logger] = {}
_root_configured = False


def _ensure_log_directory() -> None:
    """Ensure the log directory exists with proper permissions."""
    if LOG_TO_FILE and not LOG_DIR.exists():
        try:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
        except PermissionError as e:
            # Fall back to console-only logging
            print(f"[LOGGING] Cannot create log directory {LOG_DIR}: {e}", file=sys.stderr)


def _configure_root_logger() -> None:
    """Configure the root logger with handlers and formatters."""
    global _root_configured
    if _root_configured:
        return
    
    _ensure_log_directory()
    
    root = logging.getLogger("mcp_server")
    root.setLevel(getattr(logging, LOG_LEVEL, logging.INFO))
    root.handlers.clear()  # Remove any existing handlers
    
    # Choose formatter based on configuration
    if LOG_JSON:
        formatter = JSONFormatter()
    else:
        formatter = logging.Formatter(LOG_FORMAT, datefmt=LOG_DATE_FORMAT)
    
    # Console handler
    if LOG_TO_CONSOLE:
        console_handler = logging.StreamHandler(sys.stdout)
        console_handler.setLevel(getattr(logging, LOG_LEVEL, logging.INFO))
        console_handler.setFormatter(formatter)
        root.addHandler(console_handler)
    
    # File handler with rotation
    if LOG_TO_FILE and LOG_DIR.exists():
        try:
            log_file = LOG_DIR / "mcp_server.log"
            file_handler = RotatingFileHandler(
                log_file,
                maxBytes=LOG_MAX_BYTES,
                backupCount=LOG_BACKUP_COUNT,
                encoding="utf-8"
            )
            file_handler.setLevel(getattr(logging, LOG_LEVEL, logging.INFO))
            file_handler.setFormatter(formatter)
            root.addHandler(file_handler)
            
            # Separate error log file
            error_log_file = LOG_DIR / "mcp_server.error.log"
            error_handler = RotatingFileHandler(
                error_log_file,
                maxBytes=LOG_MAX_BYTES,
                backupCount=LOG_BACKUP_COUNT,
                encoding="utf-8"
            )
            error_handler.setLevel(logging.ERROR)
            error_handler.setFormatter(formatter)
            root.addHandler(error_handler)
        except Exception as e:
            print(f"[LOGGING] Cannot configure file handlers: {e}", file=sys.stderr)
    
    _root_configured = True


def get_logger(name: str) -> logging.Logger:
    """
    Get a logger instance with proper configuration.
    
    Args:
        name: Logger name, typically __name__ of the calling module.
              Will be prefixed with 'mcp_server.' if not already.
    
    Returns:
        Configured logger instance.
    
    Example:
        >>> logger = get_logger(__name__)
        >>> logger.info("Processing request", extra={"request_id": "abc123"})
    """
    # Ensure consistent namespace
    if not name.startswith("mcp_server"):
        name = f"mcp_server.{name}"
    
    if name in _loggers:
        return _loggers[name]
    
    _configure_root_logger()
    
    logger = logging.getLogger(name)
    _loggers[name] = logger
    
    return logger


# ═══════════════════════════════════════════════════════════════════════════════
# Logging Utilities
# ═══════════════════════════════════════════════════════════════════════════════

def log_exception(
    logger: logging.Logger,
    message: str,
    exc: Exception,
    *,
    include_traceback: bool = True,
    **extra_fields
) -> None:
    """
    Log an exception with consistent formatting and optional extra context.
    
    Args:
        logger: Logger instance to use.
        message: Context message describing what was happening.
        exc: The exception that occurred.
        include_traceback: Whether to include full traceback.
        **extra_fields: Additional context to include in the log.
    """
    extra = {
        "error_type": type(exc).__name__,
        "error_message": str(exc),
        **extra_fields
    }
    
    if include_traceback:
        logger.exception(message, extra=extra)
    else:
        logger.error(f"{message}: {type(exc).__name__}: {exc}", extra=extra)


def set_log_level(level: LogLevel) -> None:
    """
    Dynamically change the log level at runtime.
    
    Args:
        level: New log level (DEBUG, INFO, WARNING, ERROR, CRITICAL).
    """
    global LOG_LEVEL
    LOG_LEVEL = level
    
    numeric_level = getattr(logging, level, logging.INFO)
    root = logging.getLogger("mcp_server")
    root.setLevel(numeric_level)
    
    for handler in root.handlers:
        # Keep error handler at ERROR level
        if "error" not in getattr(handler, "baseFilename", "").lower():
            handler.setLevel(numeric_level)


def get_current_log_level() -> str:
    """Get the current log level as a string."""
    return LOG_LEVEL
