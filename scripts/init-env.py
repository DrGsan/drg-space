#!/usr/bin/env python3
"""Create .env and the local Compose helper without replacing installation files."""
import argparse
import base64
import os
from pathlib import Path
import re
import secrets


def configuration():
    template = Path(__file__).resolve().parents[1] / '.env.example'
    body = template.read_text(encoding='utf-8')
    generated = {
        'APP_SECRET': secrets.token_urlsafe(48),
        'SETUP_TOKEN': secrets.token_urlsafe(32),
        'DATA_ENCRYPTION_KEY': base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
        'POSTGRES_PASSWORD': secrets.token_urlsafe(32),
        'POSTGRES_ADMIN_PASSWORD': secrets.token_urlsafe(32),
    }
    for name, value in generated.items():
        body, count = re.subn(r'^' + name + r'=.*$', name + '=' + value, body, flags=re.MULTILINE)
        if count != 1:
            raise SystemExit('.env.example must contain exactly one ' + name + '= entry.')
    return body


def create_file(path, body, mode):
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    except FileExistsError:
        raise SystemExit(f'{path} already exists. Kept the existing file.') from None
    with os.fdopen(fd, 'w', encoding='utf-8') as output:
        output.write(body)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--setup-only', action='store_true',
                        help='Create only setup.bash next to an existing .env.')
    args = parser.parse_args()
    env = Path('.env')
    setup = Path('setup.bash')
    for path in (env, setup):
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise SystemExit(f'{path} already exists as a link or special file. Nothing changed.')
    if env.exists() and setup.exists():
        print('Kept existing .env and setup.bash. Nothing changed.')
        return
    if args.setup_only and not env.exists():
        raise SystemExit('Missing .env. Restore the original configuration before creating setup.bash.')
    if env.exists() and not args.setup_only:
        raise SystemExit('.env already exists. Keep it and run python3 scripts/init-env.py --setup-only.')
    if setup.exists():
        raise SystemExit('setup.bash already exists. Check for a missing .env before generating new keys.')

    body = None if args.setup_only else configuration()
    helper = Path(__file__).with_name('setup.bash.in').read_text(encoding='utf-8')
    if body is not None:
        create_file(env, body, 0o600)
        print('Created .env. Read SETUP_TOKEN locally for first-account setup. Never commit .env.')
    create_file(setup, helper, 0o700)
    print('Created setup.bash. Check your Compose settings in .env, then run bash setup.bash start.')


if __name__ == '__main__':
    main()
