"""Password requirements for new accounts and credential changes."""

import re
import string

from daip.shared.errors import AppError

MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 1024
MIN_ACCOUNT_FRAGMENT_LENGTH = 4

# Reject common password fragments and obvious keyboard/number sequences locally.
# Compare the normalized form only; the password used for hashing remains unchanged.
COMMON_WEAK_FRAGMENTS = (
    'password',
    'passwd',
    'passw0rd',
    'pssw0rd',
    'pssword',
    'p4ssw0rd',
    'qazwsx',
    'qwerty',
    'letmein',
    'welcome',
    'changeme',
    'iloveyou',
    'admin123',
    'abc123',
    '123456',
    'monkey',
    'dragon',
    'secret123',
    'test123',
    'login123',
    'default123',
)
SEQUENCE_ROWS = ('0123456789', 'abcdefghijklmnopqrstuvwxyz', 'qwertyuiop', 'asdfghjkl', 'zxcvbnm')
SEQUENCES = tuple(
    row[index : index + 5]
    for sequence in SEQUENCE_ROWS
    for row in (sequence, sequence[::-1])
    for index in range(len(row) - 4)
)


def _normalized(value: str) -> str:
    return re.sub(r'[^a-z0-9]', '', value.lower())


def _has_guessable_pattern(password: str, username: str) -> bool:
    normalized = _normalized(password)
    account = _normalized(username)
    # Very short identifiers can occur accidentally in independent passwords.
    if len(account) >= MIN_ACCOUNT_FRAGMENT_LENGTH and account in normalized:
        return True
    return (
        any(fragment in normalized for fragment in COMMON_WEAK_FRAGMENTS)
        or any(sequence in normalized for sequence in SEQUENCES)
        or any(re.search(r'(.)\1{3,}|(.{2,4})\2{2,}', value) for value in (normalized, password.lower()))
    )


def validate_new_password(password: str, *, username: str = '') -> None:
    if not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH:
        raise AppError('invalid_password', '新密码需要 12–1024 个字符', 422)
    requirements = (
        (re.search(r'[A-Z]', password) is not None, '大写英文字母'),
        (re.search(r'[a-z]', password) is not None, '小写英文字母'),
        (re.search(r'[0-9]', password) is not None, '数字'),
        (any(char in string.punctuation for char in password), '特殊字符'),
    )
    missing = [label for present, label in requirements if not present]
    if missing:
        raise AppError('invalid_password', '密码缺少' + '、'.join(missing), 422)
    if _has_guessable_pattern(password, username):
        raise AppError('invalid_password', '请避免常见弱密码、连续或重复字符及用户名', 422)
