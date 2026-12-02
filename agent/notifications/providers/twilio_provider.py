"""Twilio WhatsApp and SMS providers with credential redaction and error classification."""

import json
from typing import Any, Optional
from twilio.base.exceptions import TwilioRestException
from twilio.rest import Client

from agent.notifications.config import NotificationConfig, redact_secrets
from agent.notifications.providers.base import MessageProvider, ProviderResult

# Twilio error codes that must stop the batch or never be retried.
_AUTH_OR_BALANCE_CODES = {20003, 20004, 20005}
_NON_RETRYABLE_RECIPIENT_CODES = {21211, 21408, 21610, 21612, 21614, 63016}


def _classify_twilio_error(exc: TwilioRestException, secrets: tuple[str, ...]) -> ProviderResult:
    """Classify TwilioRestException into retryable vs permanent/fatal without leaking secrets."""
    code = getattr(exc, "code", None)
    status = getattr(exc, "status", None)
    safe_msg = redact_secrets(str(exc), extra_secrets=secrets)

    if status == 401 or code in _AUTH_OR_BALANCE_CODES or "balance" in safe_msg.lower():
        return ProviderResult(
            accepted=False,
            provider="twilio",
            delivery_status="failed",
            error=f"Twilio auth/balance error (code={code}): {safe_msg}",
            retryable=False,
            fatal_batch_error=True,
        )

    if code in _NON_RETRYABLE_RECIPIENT_CODES or (status is not None and 400 <= status < 500 and status != 429):
        return ProviderResult(
            accepted=False,
            provider="twilio",
            delivery_status="failed",
            error=f"Twilio rejected request (code={code}): {safe_msg}",
            retryable=False,
            fatal_batch_error=False,
        )

    return ProviderResult(
        accepted=False,
        provider="twilio",
        delivery_status="failed",
        error=f"Twilio transient error (status={status}, code={code}): {safe_msg}",
        retryable=True,
        fatal_batch_error=False,
    )


class _BaseTwilioProvider(MessageProvider):
    """Shared Twilio REST client setup and safe exception handling."""

    def __init__(self, config: NotificationConfig, client: Optional[Any] = None) -> None:
        self.config = config
        self._client = client

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        if not self.config.twilio_account_sid or not self.config.twilio_auth_token:
            raise ValueError("Missing TWILIO_ACCOUNT_SID or TWILIO_AUTH_TOKEN.")
        return Client(self.config.twilio_account_sid, self.config.twilio_auth_token)

    def _secrets(self) -> tuple[str, ...]:
        return (self.config.twilio_account_sid, self.config.twilio_auth_token)


class TwilioWhatsApp(_BaseTwilioProvider):
    """Send WhatsApp messages via Twilio sandbox or approved production Content Templates."""

    def send(self, to: str, channel: str, message: str, **kwargs: object) -> ProviderResult:
        try:
            client = self._get_client()
            from_num = self.config.twilio_whatsapp_from
            if not from_num:
                raise ValueError("Missing TWILIO_WHATSAPP_FROM.")
            wa_from = from_num if from_num.startswith("whatsapp:") else f"whatsapp:{from_num}"
            wa_to = to if to.startswith("whatsapp:") else f"whatsapp:{to}"

            create_kwargs: dict[str, Any] = {"from_": wa_from, "to": wa_to}
            if self.config.twilio_status_callback_url:
                create_kwargs["status_callback"] = self.config.twilio_status_callback_url

            language = str(kwargs.get("language", "English"))
            use_freeform = bool(kwargs.get("use_freeform_session", False))
            if self.config.notify_mode == "live" and not use_freeform:
                template_sid = (
                    self.config.twilio_wa_template_hi
                    if language == "Hindi"
                    else self.config.twilio_wa_template_en
                )
                if not template_sid:
                    raise ValueError(f"Missing approved WhatsApp ContentSid for {language}.")
                create_kwargs["content_sid"] = template_sid
                create_kwargs["content_variables"] = json.dumps(
                    {
                        "1": str(kwargs.get("appointment_date", "")),
                        "2": str(kwargs.get("department", "") or "OPD"),
                    }
                )
            else:
                create_kwargs["body"] = message

            msg = client.messages.create(**create_kwargs)
            return ProviderResult(
                accepted=True,
                provider="twilio_whatsapp",
                provider_message_id=getattr(msg, "sid", None),
                delivery_status="sent",
            )
        except TwilioRestException as exc:
            return _classify_twilio_error(exc, self._secrets())
        except Exception as exc:
            return ProviderResult(
                accepted=False,
                provider="twilio_whatsapp",
                delivery_status="failed",
                error=redact_secrets(str(exc), extra_secrets=self._secrets()),
                retryable=not isinstance(exc, ValueError),
                fatal_batch_error=isinstance(exc, ValueError) and "TWILIO_" in str(exc),
            )


class TwilioSMS(_BaseTwilioProvider):
    """Send short SMS messages via Twilio (keep Hindi Unicode concise)."""

    def send(self, to: str, channel: str, message: str, **kwargs: object) -> ProviderResult:
        try:
            client = self._get_client()
            if not self.config.twilio_sms_from:
                raise ValueError("Missing TWILIO_SMS_FROM.")

            create_kwargs: dict[str, Any] = {
                "from_": self.config.twilio_sms_from,
                "to": to,
                "body": message,
            }
            if self.config.twilio_status_callback_url:
                create_kwargs["status_callback"] = self.config.twilio_status_callback_url

            msg = client.messages.create(**create_kwargs)
            return ProviderResult(
                accepted=True,
                provider="twilio_sms",
                provider_message_id=getattr(msg, "sid", None),
                delivery_status="sent",
            )
        except TwilioRestException as exc:
            return _classify_twilio_error(exc, self._secrets())
        except Exception as exc:
            return ProviderResult(
                accepted=False,
                provider="twilio_sms",
                delivery_status="failed",
                error=redact_secrets(str(exc), extra_secrets=self._secrets()),
                retryable=not isinstance(exc, ValueError),
                fatal_batch_error=isinstance(exc, ValueError) and "TWILIO_" in str(exc),
            )
