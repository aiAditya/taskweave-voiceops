from dataclasses import dataclass

from app.config import settings
from app.domain.exceptions import InvalidAudioError

ALLOWED_AUDIO_MIME_TYPES = {
    "audio/webm",
    "audio/wav",
    "audio/x-wav",
    "audio/wave",
    "audio/mp4",
    "audio/m4a",
    "audio/mpeg",
    "audio/mp3",
    "audio/ogg",
}


@dataclass(frozen=True)
class ValidatedAudio:
    data: bytes
    mime_type: str


def validate_audio_upload(data: bytes, content_type: str | None) -> ValidatedAudio:
    if not data:
        raise InvalidAudioError("Audio payload is empty.")
    if len(data) > settings.max_audio_bytes:
        raise InvalidAudioError(
            f"Audio file exceeds maximum allowed size of {settings.max_audio_bytes // (1024 * 1024)} MB.",
            status_code=413,
        )

    base_mime = (content_type or "").split(";")[0].strip().lower()
    if base_mime not in ALLOWED_AUDIO_MIME_TYPES:
        raise InvalidAudioError(
            f"Unsupported audio MIME type '{base_mime or 'unknown'}'. "
            "Supported types: audio/webm, audio/wav, audio/mp4, audio/mpeg, audio/ogg."
        )

    normalized_mime = "audio/wav" if base_mime in {"audio/x-wav", "audio/wave"} else base_mime
    return ValidatedAudio(data=data, mime_type=normalized_mime)
