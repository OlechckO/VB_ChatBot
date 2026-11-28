"""
Signup parser — extracts ONLY the Google Sheet URL from the pasted email.
The original message text is posted as-is, no reformatting.
"""

import re

def extract_sheet_url(text: str) -> str | None:
    """
    Find a Google Sheets URL anywhere in the pasted text.
    Returns the URL string or None if not found.
    """
    # Match full Google Sheets URLs
    pattern = r'https://docs\.google\.com/spreadsheets/[^\s\)\]\>\"\'"]+'
    match = re.search(pattern, text)
    if match:
        url = match.group(0).rstrip('.,;)')
        return url
    return None


def strip_command(text: str) -> str:
    """Remove the /signup_post command from the start of the message."""
    text = text.strip()
    if text.startswith("/signup_post"):
        text = text[len("/signup_post"):].strip()
    return text
