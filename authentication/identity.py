from django.db.models.functions import Lower, Trim

from core.models import User


def accounts_for_email(email):
    return (
        User.objects.exclude(email__regex=r'^\s*$')
        .annotate(normalized_email=Lower(Trim('email')))
        .filter(normalized_email=email.strip().lower())
    )
