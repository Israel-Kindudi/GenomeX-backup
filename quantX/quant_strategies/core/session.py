from datetime import datetime, timezone


def classify_session(timestamp: datetime) -> str:
    """Classify a timestamp using the live UTC session boundaries.

    Naive timestamps are treated as UTC; timezone-aware timestamps are converted
    to UTC before classification.
    """
    if timestamp.tzinfo is not None and timestamp.utcoffset() is not None:
        timestamp = timestamp.astimezone(timezone.utc)

    hour = timestamp.hour
    if hour < 8:
        return "ASIAN"
    if hour < 13:
        return "LONDON"
    if hour < 17:
        return "NY_OVERLAP"
    if hour < 21:
        return "NY_AFTERNOON"
    return "DEAD_ZONE"
