import re

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError


def validate_account_password(password, user=None):
    if len(password) > 4096:
        raise ValidationError('Use a password of at most 4096 characters.')
    if len(password) < 12 or not all(re.search(pattern, password)
                                     for pattern in (r'[A-Z]', r'[a-z]', r'\d', r'[^\w\s]')):
        raise ValidationError('Use at least 12 characters with upper/lowercase, a number, and a symbol.')
    validate_password(password, user=user)
