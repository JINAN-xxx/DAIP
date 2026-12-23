import pytest

from daip.modules.identity.password_policy import validate_new_password
from daip.shared.errors import AppError


@pytest.mark.parametrize(
    ('password', 'username', 'expected_fragment'),
    [
        ('short7!M', 'member', '12–1024'),
        ('silvermosaic7!', 'member', '大写'),
        ('MOSAICVELVET7!', 'member', '小写'),
        ('Mosaic!VelvetHill', 'member', '数字'),
        ('Mosaic7 VelvetHill', 'member', '特殊字符'),
        ('Welcome!Mosaic7', 'member', '常见弱密码'),
        ('P@ssw0rd!Mosaic7', 'member', '常见弱密码'),
        ('Mosaic!87654Z', 'member', '常见弱密码'),
        ('Mosaic7!aaaaZ', 'member', '常见弱密码'),
        ('Mn7!Mn7!Mn7!', 'member', '常见弱密码'),
        ('Mosaic7!memberZ', 'member', '用户名'),
        ('Mosaic7!青青青青Z', 'member', '常见弱密码'),
    ],
)
def test_rejects_passwords_that_violate_requirements(password: str, username: str, expected_fragment: str) -> None:
    with pytest.raises(AppError) as error:
        validate_new_password(password, username=username)
    assert error.value.code == 'invalid_password'
    assert error.value.status_code == 422
    assert expected_fragment in error.value.message
    assert password not in error.value.message


@pytest.mark.parametrize('password', ['Quartz7!RiverTide', ' R7!m青岚落叶湖泊山谷 '])
def test_accepts_passwords_meeting_requirements(password: str) -> None:
    validate_new_password(password, username='member')


def test_length_counts_unicode_code_points_and_keeps_upper_bound() -> None:
    password = 'Z7!m' + ''.join(chr(0x4E00 + index) for index in range(1020))
    validate_new_password(password)
    with pytest.raises(AppError, match='12–1024'):
        validate_new_password(password + '字')
