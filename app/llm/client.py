from anthropic import AsyncAnthropic

from app.config import Settings


def build_anthropic_client(settings: Settings) -> AsyncAnthropic:
    """Async Anthropic client.

    Without ANTHROPIC_API_KEY in the settings, the SDK resolves credentials itself
    (environment variables or an `ant auth login` profile).
    """
    key = settings.anthropic_api_key
    return AsyncAnthropic(api_key=key.get_secret_value() if key else None)
