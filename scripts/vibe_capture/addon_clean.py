import re


def clean_text(text):
    text = re.sub(r'mstrl_[A-Za-z0-9_-]+', '<REDACTED_API_KEY>', text)
    text = re.sub(r'[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}', '<REDACTED_EMAIL>', text)
    return text.replace('RateMY', '<USER>')
