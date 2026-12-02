"""Provider abstraction for WhatsApp and SMS messaging."""

from abc import ABC, abstractmethod
from typing import Literal, Optional
from pydantic import BaseModel


class ProviderResult(BaseModel):
    """Normalized outcome from sending a single message."""

    accepted: bool
    provider: str
    provider_message_id: Optional[str] = None
    delivery_status: Literal["sent", "failed"] = "failed"
    error: Optional[str] = None
    retryable: bool = False
    fatal_batch_error: bool = False


class MessageProvider(ABC):
    """Base interface for all notification providers."""

    @abstractmethod
    def send(self, to: str, channel: str, message: str, **kwargs: object) -> ProviderResult:
        """Send a message to an E.164 recipient and return a ProviderResult."""
