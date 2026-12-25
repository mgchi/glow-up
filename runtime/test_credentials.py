"""What counts as a credential. Each made-up one is built from parts, so that no scanner takes this file for one that holds some."""

import os
import time
import unittest
from unittest.mock import patch

import credentials
from test_support import TOKEN

VALUE = 'a1B2c3D4' * 4
NAME, KEY, BEARER, HOST = 'pass' + 'word', 'api' + '_key', 'Bear' + 'er', '@db.example.invalid'


class CredentialTests(unittest.TestCase):
    def assert_kinds(self, kind: str, *texts: str) -> None:
        for text in texts:
            with self.subTest(text=text):
                self.assertEqual(set(credentials.found(f'Before {text}').values()), {kind} if kind else set())

    def test_the_tokens_of_providers(self) -> None:
        starts = ('sk-', 'sk-ant-', 'sk-proj-', 'gho_', 'ghs_', 'github_pat_', 'glpat-', 'xox' + 'b-', 'sk_live_', 'rk_live_')
        self.assert_kinds('an access token', TOKEN, f'npm_{VALUE}{VALUE[:4]}', f'AIza{VALUE}{VALUE[:3]}', 'AKIA' + 'ABCD1234' * 2, 'ASIA' + 'ABCD1234' * 2,
                          *(start + VALUE for start in starts), f'({TOKEN})', f'"{TOKEN}",', f'x={TOKEN}', f'{TOKEN}\n')

    def test_a_bearer_token(self) -> None:
        self.assert_kinds('a bearer token', f'{BEARER} {VALUE}', f'authorization: {BEARER.lower()}  {VALUE}', f"-H 'Authorization: {BEARER} {VALUE}'")
        # Prose holds no digit there.
        self.assert_kinds('', f'{BEARER} $TOKEN', f'{BEARER} <the token of the account>', f'the {BEARER} responsibilities-of-the-new-team', f'{BEARER} {VALUE[:23]}')

    def test_a_url_with_a_password(self) -> None:
        self.assert_kinds('a URL with a password', *(f'{scheme}://sam:{VALUE[:9]}{HOST}/app' for scheme in ('https', 'postgres', 'postgresql', 'mysql', 'mongodb+srv', 'redis')),
                          f'redis://:{VALUE[:9]}{HOST}')
        self.assert_kinds('', 'https://example.invalid:8080/a@b', f'https://sam{HOST}', f'https://sam:${{SECRET_WORD}}{HOST}', f'postgres://user:<your-word>{HOST}')

    def test_an_example_is_no_credential(self) -> None:
        def url(word: str, host: str, user: str = 'app') -> str:
            return 'postgres://' + user + ':' + word + '@' + host + '/app'

        # The first two are the names of styles in every notebook that shows a scikit-learn model.
        self.assert_kinds('', 'sk-' + 'toggleable__label-arrow', 'sk-' + 'estimator-doc-link-hover', 'sk-' + 'x' * 32, 'sk-' + '1234567890abcdef' * 2, 'ghp' + '_' + 'X' * 36, 'github' + '_pat_your_token_goes_here_1',
                          'xox' + 'b-your-bot-token', 'AKIA' + 'IOSFODNN7' + 'EXAMPLE', KEY + '=change-me-in-production-1', 'SECRET' + '_KEY = "django-insecure-' + VALUE + '"')
        for word in (NAME, NAME.upper(), 'REDACTED', '[redacted]', 'secret', 'postgres', f'your-{NAME}', f'my{NAME}1', 'changeme', 'example1', 'xxxxxxxx'):
            self.assert_kinds('', url(word, 'host:5432'))
        for host in ('localhost', 'localhost:5432', '127.0.0.1', 'db', 'postgres:5432', 'host.docker.internal'):
            self.assert_kinds('', url(VALUE[:9], host))
        self.assert_kinds('a URL with a password', url(VALUE[:9], HOST[1:], user=NAME), url(VALUE[:9], 'prod-db'), url(VALUE[:9], 'localhost.example.invalid'))

    def test_a_private_key(self) -> None:
        dashes = '-' * 5
        for kind in ('', 'RSA ', 'OPENSSH ', 'EC '):
            begin, end = (f'{dashes}{part} {kind}PRIVATE KEY{dashes}' for part in ('BEGIN', 'END'))
            self.assert_kinds('a private key', begin, f'{begin}\n{VALUE}\n{end}')
            self.assertEqual(credentials.redact(f'x {begin}\n{VALUE}\n{end} y'), 'x [REDACTED] y')
        self.assert_kinds('', f'{dashes}BEGIN PUBLIC KEY{dashes}')

    def test_a_password_or_key_however_it_is_spaced_and_quoted(self) -> None:
        value = VALUE[:16]
        self.assert_kinds('a password or key', f'{NAME}={value}', f'{NAME} = {value}', f'{NAME}:\t{value};', f'"{NAME}" : "{value}"', f'{NAME}  "  =  \'{value}\'', f'{NAME} =\n{value}',
                          f'{KEY}={value},', f'API-KEY: {value}\n', f'client_secret = {value}\nnext', f'aws_secret_access_key={value}', f"refresh-token = '{value}'", f'{NAME}=={value}',
                          f'{NAME}={value}{value}', f'connect({NAME}="{value}")')
        # A shorter value, one that ends in another character, or no sign between the two.
        self.assert_kinds('', f'{NAME}={value[:15]}', f'{NAME}={value}!', f'{NAME} {value}', f'my{NAME}={value}', f"{NAME} '=' {value}")
        # Code and prose that hold no value. Glow Up 0.3 took most of these for a password.
        self.assert_kinds('', f'{NAME} = os.environ["DATABASE_WORD_1"]', f'{NAME}=settings.database.word1', f'{NAME}=correct-horse-battery-staple', f'{NAME}: ${{DATABASE_WORD}}',
                          f'{KEY}=your-key-goes-here-please', f'{NAME}={"1234567890" * 2}', f'{NAME}={"-" * 20}')

    def test_the_usual_names_in_a_file_of_secrets(self) -> None:
        for name in ('DB_PASSWORD', 'SENDGRID_API_KEY', 'TWILIO_AUTH_TOKEN', 'GITHUB_CLIENT_SECRET', 'STRIPE_SECRET_KEY', 'JWT_SECRET', 'STRIPE_WEBHOOK_SECRET', 'GITHUB_TOKEN', 'TELEGRAM_BOT_TOKEN', 'CLOUDFLARE_API_TOKEN',
                     'SUPABASE_SERVICE_ROLE_KEY', 'ENCRYPTION_KEY', 'SECRET_KEY_BASE', 'secret_key_base', 'db_password', 'dbPassword', 'stripeApiKey', 'MY_NEXTAUTH_SECRET'):
            self.assert_kinds('a password or key', f'{name}={VALUE}', f'export {name}="{VALUE}"', f'"{name}": "{VALUE}"', f'{name}: {VALUE}')
        # A value that is only words and short numbers, as in a test or a template.
        words = ('test-secret-at-least-32-characters-long', 'super-secret-jwt-token-with-at-least-32-characters-long', 'test_secret_for_ci_only_1', 'x-csrf-token-header-v2-32', 'LOCAL-DEVELOPMENT-ONLY-2026')
        self.assert_kinds('', *(f'{name}{sign}{word}"' for name in ('JWT_SECRET', 'NEXTAUTH_SECRET', NAME) for sign in ('=', ': "', " = '") for word in words))
        self.assert_kinds('a password or key', *(f'JWT_SECRET={word}' for word in ('test-a1b2c3d4e5f6', 'horse-Battery7-staple', 'word-12345-word-1', 'aB3-dE5-gH7-jK9-mN1')))
        # What code and pages say of one, a key for every visitor of a page, and names of other things.
        self.assert_kinds('', f'NEXT_PUBLIC_SEARCH_API_KEY={VALUE}', f'VITE_API_KEY={VALUE}', f'csrf_token={VALUE}', f'page_token: {VALUE}', 'private_key: PKCS7PrivateKeyTypes', f'CACHE_KEY=node-modules-{VALUE}',
                          'DB_PASSWORD=$DB_PASSWORD_1', 'JWT_SECRET=${JWT_SECRET_1}', 'JWT_SECRET=process.env.JWT_SECRET_1', f'DB_PASSWORD={VALUE[:9]}', 'GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN_1 }}', f'TOKEN_{VALUE}')

    def test_a_text_without_what_the_environment_holds(self) -> None:
        held = {'MADE_UP_API_KEY': 'held "value" 1', 'MADE_UP_SECRET': 'line one\nline two of it', 'MADE_UP_NAME': 'a public name', 'SHORT_TOKEN': 'on'}
        with patch.dict(os.environ, held, clear=True):
            text = credentials.redact('held "value" 1, held \\"value\\" 1, line two of it, a public name, on ' + TOKEN)
        self.assertEqual(text, '[REDACTED], [REDACTED], [REDACTED], a public name, on [REDACTED]')

    def test_a_long_run_is_read_once(self) -> None:
        for text in (NAME + ' ' * 200_000 + 'x', NAME + '=' + 'a' * 200_000 + '!', BEARER + ' ' + 'a' * 200_000, 'https://' + 'a' * 200_000, 'https://a:' + 'b' * 200_000,
                     'sk-' * 60_000, 'xox' + 'b-' * 90_000, (NAME + '=') * 20_000, (NAME + '=1') * 20_000 + '!', f'{BEARER}=' * 30_000, 'BEGIN ' * 30_000, '-' * 5 + 'BEGIN PRIVATE KEY' + '-' * 5 + 'a' * 200_000, ('-' * 5 + 'BEGIN PRIVATE KEY' + '-' * 5) * 10_000, 'z' * 1_000_000, '0123456789abcdef' * 10_000):
            with self.subTest(text=text[:20]):
                started = time.monotonic()
                credentials.found(text)
                self.assertLess(time.monotonic() - started, 1)


if __name__ == '__main__':
    unittest.main()
