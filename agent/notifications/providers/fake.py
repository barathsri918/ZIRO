"""In-memory FakeProvider for deterministic, network-free unit tests."""

import uuid
from typing import Literal
from agent.notifications.providers.base import MessageProvider, ProviderResult


class FakeProvider(MessageProvider):
    """Records outbound messages in memory without making any network calls."""

    def __init__(
        self,
        mode: Literal["accept", "transient_fail", "permanent_fail", "auth_fail"] = "accept",
    ) -> None:
        self.mode = mode
        self.sent_calls: list[dict[str, object]] = []

    def send(self, to: str, channel: str, message: str, **kwargs: object) -> ProviderResult:
        self.sent_calls.append({"to": to, "channel": channel, "message": message, "kwargs": kwargs})
        if self.mode == "accept":
            return ProviderResult(
                accepted=True,
                provider="fake",
                provider_message_id=f"FAKE_{uuid.uuid4().hex[:12]}",
                delivery_status="sent",
            )
        if self.mode == "transient_fail":
            return ProviderResult(
                accepted=False,
                provider="fake",
                delivery_status="failed",
                error="Simulated 503 transient failure",
                retryable=True,
            )
        if self.mode == "auth_fail":
            return ProviderResult(
                accepted=False,
                provider="fake",
                delivery_status="failed",
                error="Simulated 401 authentication failure",
                retryable=False,
                fatal_batch_error=True,
            )
        return ProviderResult(
            accepted=False,
            provider="fake",
            delivery_status="failed",
            error="Simulated 400 invalid recipient number",
            retryable=False,
        )
