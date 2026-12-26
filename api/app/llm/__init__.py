"""The AI provider layer. Every AI call in the app goes through here (architecture §14).

Providers: `claude_foundry.ClaudeFoundryProvider` and `openai_foundry.GptFoundryProvider`.
"""

from app.llm.base import (
    ChatMessage,
    ContentRefused,
    ImageInput,
    JsonSchema,
    LLMConfigError,
    LLMError,
    LLMProvider,
    LLMProviderError,
    LLMRefusalError,
    RateLimited,
    RequestTooLarge,
    SchemaValidationError,
    Usage,
)

__all__ = [
    "ChatMessage",
    "ContentRefused",
    "ImageInput",
    "JsonSchema",
    "LLMConfigError",
    "LLMError",
    "LLMProvider",
    "LLMProviderError",
    "LLMRefusalError",
    "RateLimited",
    "RequestTooLarge",
    "SchemaValidationError",
    "Usage",
]
