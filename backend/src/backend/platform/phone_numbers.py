"""One way to write a phone number, so we can compare two of them."""

import re


def read_phone_number(text: str) -> str | None:
    """Turn "250-555-0177" into "+12505550177", as Twilio needs it. None: not a number.

    Without a country in front, it is a number in Canada or the United States.
    """
    digits = re.sub(r"\D", "", text)
    if text.strip().startswith("+"):
        return f"+{digits}" if 8 <= len(digits) <= 15 else None
    if len(digits) == 10:
        return f"+1{digits}"
    if len(digits) == 11 and digits.startswith("1"):
        return f"+{digits}"
    return None
