"""One password policy for account creation and password changes."""
from app.i18n import message as localized_message
from typing import Annotated
from unicodedata import category, normalize
from pydantic import AfterValidator,Field

def validate_password(value):
    if not (any(c.islower() for c in value) and any(c.isupper() for c in value) and any(c.isdecimal() for c in value)):
        raise ValueError(localized_message('thePasswordMustContainBothUppercaseAndLowercase'))
    return value

NewPassword=Annotated[str,Field(min_length=12,max_length=256),AfterValidator(validate_password)]

def validate_password_symbol(value):
    if not any(category(character)[0] in ('P', 'S') for character in value):
        raise ValueError(localized_message('passwordRequiresSpecialCharacter'))
    return value

PASSWORD_REQUIRES_FACTOR = '_password_requires_2fa'
PENDING_KEYS=('_pending_totp','_pending_until','_pending_codes','_pending_counter','_pending_session','_pending_password')

def validate_password_choice(value, require_2fa):
    if not require_2fa:
        if len(value) < 12:
            raise ValueError(localized_message('thePasswordMustContainBothUppercaseAndLowercase'))
        return validate_password_symbol(validate_password(value))
    normalized = normalize('NFKC', value).strip().casefold()
    compact = ''.join(character for character in normalized if character.isalpha())
    if (len(normalized) < 8 or normalized.isdecimal() or len(set(normalized)) < 3
            or compact in {'password', 'qwerty', 'admin', 'administrator', 'letmein', 'welcome',
                           'iloveyou', 'trustnoone', 'passwordpassword', 'qwertyqwerty',
                           'пароль', 'парольпароль', 'йцукен', 'администратор'}):
        raise ValueError(localized_message('passwordTooCommonFor2Fa'))
    return value

def clear_enrollment(settings):
    for key in PENDING_KEYS:settings.pop(key,None)

def set_password_mode(settings, require_2fa, hint):
    if require_2fa:
        settings[PASSWORD_REQUIRES_FACTOR] = True
        settings.pop('_two_factor_disabled', None)
    else:
        settings.pop(PASSWORD_REQUIRES_FACTOR, None)
    settings['_password_hint'] = hint.strip()
