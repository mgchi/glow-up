"""What a credential looks like. The guard refuses to send one, and nothing that Glow Up keeps or loads holds one."""

import json
import os
import re

# Each run of blanks and each value is taken whole and never given back, and ends where the next one may start or after a set length. So the
# time grows only with the length of a text.
PATTERNS = {
    'an access token': re.compile(
        r'\b(?:sk-(?=[A-Za-z_-]{0,60}+[0-9])[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{25,}|github_pat_[A-Za-z0-9_]{25,}|glpat-[A-Za-z0-9_-]{20,}'
        r'|xox[abeprs]-(?=[A-Za-z-]{0,60}+[0-9])[A-Za-z0-9-]{10,}|(?:sk|rk)_live_[A-Za-z0-9]{16,}|npm_[A-Za-z0-9]{36}|AIza[A-Za-z0-9_-]{35}|(?:AKIA|ASIA)[A-Z0-9]{16})\b'),
    'a bearer token': re.compile(r'(?i)\bBearer\s+(?=[A-Za-z_.~+/=-]*+[0-9])[A-Za-z0-9_.~+/=-]{24,}+'),
    'a URL with a password': re.compile(
        r'(?i)\b(?:https?|postgres(?:ql)?|mysql|mongodb(?:\+srv)?|rediss?|amqps?)://[^\s/:@]*+:[^\s/@${}<>]{6,}@[^\s\'"]++'),
    'a private key': re.compile(r'-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----(?:(?:[^-]|-(?!----(?:BEGIN|END) ))*+-----END (?:[A-Z0-9]+ )*PRIVATE KEY-----)?'),
    # A name such as `DB_PASSWORD`, `dbPassword` or `JWT_SECRET`, and a value with a letter and a digit in it. One with a dot in it is code
    # that reads the value from somewhere else.
    'a password or key': re.compile(
        r'(?i)(?:(?-i:(?<![A-Za-z0-9])|(?<=[a-z0-9])(?=[A-Z]))'
        r'(?:(?:api|secret(?:[_-]?access)?)[_-]?key(?:_base)?|(?:access|api|auth|refresh)[_-]?token|client[_-]?secret|password|passwd)'
        r'|(?-i:(?<=[A-Z0-9]_)(?:SECRET|TOKEN)|(?:ENCRYPTION|PRIVATE|ROLE|SIGNING)_KEY))'
        r'\s*+(?:["\']\s*+)?[:=]\s*+["\']?(?=[A-Za-z+/_=-]{0,500}+[0-9])(?=[0-9+/_=-]{0,500}+[A-Za-z])[A-Za-z0-9+/_=-]{16,500}+(?=["\'\s,;)}]|$)'),
}
# What stands for a secret in an example, the words that a sample database is opened with, and the places where one runs on this computer.
EXAMPLE = re.compile(r'(?i)x{5}|\*{3}|\.{3}|12345678|abcdefgh|example|placeholder|redacted|change[_-]?me|insecure|dummy|your[_-]')
# How the name of a key starts that every visitor of a web page can read.
PUBLIC = re.compile(r'(?:PUBLIC|VITE|REACT_APP|GATSBY)_\w*$')
SAMPLE = re.compile(r'(?i)\A[^:]*://[^\s/:@]*:(?:(?:my|your)?[_-]?(?:pass(?:word|wd)?|pwd|secret|postgres(?:ql)?|mysql|admin|user(?:name)?)[_-]?\d{0,4}@'
                    r'|[^@]*@(?:localhost|127\.[\d.]+|0\.0\.0\.0|\[::1\]|host\.docker\.internal|db|database|postgres(?:ql)?|mysql|mariadb|mongo(?:db)?|redis'
                    r'|rabbitmq)(?![\w.-]))')
# A value made of plain words, as in `test-secret-at-least-32-characters-long`.
WORDS = re.compile(r'[:=]\s*["\']?(?:[a-z]+|[A-Z]+|v?\d{1,4})(?:[-_](?:[a-z]+|[A-Z]+|v?\d{1,4}))+\Z')
SECRET_NAME = re.compile(r'(?i)(?:key|token|password|secret|credential)(?:$|_)')
REMOVED = '[REDACTED]'


def found(text: str) -> dict[str, str]:
    """Each credential in a text, with what kind it is."""
    values = {kind: {match.group() for match in pattern.finditer(text) if not PUBLIC.search(text, max(0, match.start() - 50), match.start())}
              for kind, pattern in PATTERNS.items()}
    # Of a URL, only what comes before the host can be an example.
    return {value: kind for kind, all_of_it in values.items() for value in all_of_it
            if not EXAMPLE.search(value.split('@')[0]) and not SAMPLE.match(value) and not WORDS.search(value)}


def redact(text: str) -> str:
    """A text without its credentials, and without the ones this process holds in its environment."""
    held = {part for name, value in os.environ.items() if SECRET_NAME.search(name)
            for part in (value, *value.splitlines()) if len(part.strip()) >= 8}
    for secret in sorted(held, key=len, reverse=True):
        text = text.replace(secret, REMOVED).replace(json.dumps(secret)[1:-1], REMOVED)
    for pattern in PATTERNS.values():
        text = pattern.sub(REMOVED, text)
    return text
