class TradingBotError(Exception):
    """Base exception for all trading bot errors."""
    pass


class ExchangeError(TradingBotError):
    """Raised when exchange API call fails."""
    pass


class ExchangeConnectionError(ExchangeError):
    """Raised when exchange is unreachable."""
    pass


class InsufficientBalanceError(ExchangeError):
    """Raised when account balance is below minimum threshold."""
    pass


class LLMError(TradingBotError):
    """Raised when LLM API call fails."""
    pass


class LLMConnectionError(LLMError):
    """Raised when DeepSeek API is unreachable."""
    pass


class LLMResponseValidationError(LLMError):
    """Raised when LLM response fails schema validation."""
    pass


class RiskManagerError(TradingBotError):
    """Raised by risk manager on critical failures."""
    pass


class ExecutionError(TradingBotError):
    """Raised when order execution fails."""
    pass


class OrderDuplicateError(ExecutionError):
    """Raised when duplicate order is detected."""
    pass


class DatabaseError(TradingBotError):
    """Raised on database operation failures."""
    pass


class ConfigurationError(TradingBotError):
    """Raised on invalid configuration."""
    pass


class PipelineLockError(TradingBotError):
    """Raised when trading pipeline is already running for a symbol."""
    pass
