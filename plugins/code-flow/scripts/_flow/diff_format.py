"""Labels and the line model shared by the fix-delta diff renderer and its parsers."""

import re

NULL_DIFF_LABEL = '/dev/null'
BINARY_DIFF_LINE = 'Binary files differ'
NO_NEWLINE_DIFF_LINE = '\\ No newline at end of file'

_LONE_CARRIAGE_RETURN_RE = re.compile(r'\r(?!\n)')


def split_lines_at_newline(text):
    lines = [f'{line}\n' for line in text.split('\n')]
    lines[-1] = lines[-1][:-1]
    return lines if lines[-1] else lines[:-1]


def has_lone_carriage_return(text):
    return _LONE_CARRIAGE_RETURN_RE.search(text) is not None
