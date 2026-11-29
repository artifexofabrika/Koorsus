"""Myarra parsing functions. Pure, no I/O, unit-testable."""
import re

KNOWN_STATIONS = ['Filler', 'Seamer', 'Labeler', 'Packaging', 'Quality',
                  'Conveyor', 'Palletizer', 'Wrapper', 'Capper']
LINE_WORDS = {'one':1,'two':2,'three':3,'four':4,'five':5,'six':6,'seven':7,'eight':8}
NUMBER_WORDS = {'one':1,'two':2,'three':3,'four':4,'five':5,'six':6,'seven':7,'eight':8,
                'nine':9,'ten':10,'eleven':11,'twelve':12}

# Job number: WO-2026-001, w0-2026-001, 20-2026-001, work order 2026-001,
# order 2026-001. Two capture groups: the four-digit run and the three-digit run.
# A82, agreed 2026-11-29. The tail group was (\d{3}), exactly three digits, and
# every job number in the home dataset has five: 579 of 579 were truncated to
# WO-2026-415, which matches no job, so every command that named a job answered
# "No job found". The two digits left behind were not discarded either: they
# survived _strip_job_and_hour and merged into the units figure, so
# "running WO-2026-41564 hour 5, 1000 units" parsed bottles as 641,000.
#
# Widened to three or more. A plant that numbers to five digits is not doing
# anything unusual; the parser was the thing making an assumption.
JOB_RE = re.compile(
    r'(?:(?:[wW][oO0])|(?:work\s+order)|(?:order)|\d{2})[\s-]*(\d{4})[\s-]*(\d{3,})',
    re.IGNORECASE)
HOUR_RE = re.compile(r'\bhour\s*(\d+)\b', re.IGNORECASE)
HOUR_WORD_RE = re.compile(
    r'\bhour\s+(one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\b',
    re.IGNORECASE)
HOUR_PREFIX_RE = re.compile(r'(?<![a-zA-Z])h\s*(\d+)\b', re.IGNORECASE)
LINE_DIGIT_RE = re.compile(r'\bline\s*(\d+)\b', re.IGNORECASE)
LINE_WORD_RE = re.compile(
    r'\bline\s+(one|two|three|four|five|six|seven|eight)\b', re.IGNORECASE)
BOTTLES_RE = re.compile(
    r'(\d[\d, ]*\d|\d)\s*(?:good\s+)?(?:bottles?|btl|units?|containers?|cans?|jars?|cases?|parts?|pcs?|pieces?)\b',
    re.IGNORECASE)
DOWNTIME_RE = re.compile(
    r'(\d+(?:\.\d+)?)\s*(?:min|minutes?)\s+(?:of\s+)?(?:downtime|down)\b'
    r'\s*(?:at|on)?\s*(?:the\s+)?(.*?)(?:,|$)',
    re.IGNORECASE)

# A76, agreed 2026-11-29. The bot's own downtime prompt offers "2 min filler jam"
# as its example and nothing matched it: the pattern above requires the word
# downtime or down after the minutes. The operator did what he was told and the
# loss was dropped, and because downtime_asked had already been set the bot did
# not ask again.
#
# This second pattern accepts a reason in place of the keyword, but only when the
# reason does not begin with a digit. Without that guard the loosening would read
# the production minutes as a downtime event: "record H5 60 min 9000 units" is
# one space away from "60 min 9000". Unit words are rejected for the same reason.
DOWNTIME_REASON_RE = re.compile(
    r'(\d+(?:\.\d+)?)\s*(?:min|minutes?)\s+(?:of\s+)?(?:at|on)?\s*(?:the\s+)?'
    r'([^\d\s,][^,]*?)(?:,|$)',
    re.IGNORECASE)

_UNIT_WORDS = {'unit', 'units', 'case', 'cases', 'container', 'containers',
               'bottle', 'bottles', 'btl', 'part', 'parts', 'pcs', 'piece',
               'pieces', 'jar', 'jars', 'can', 'cans'}


def _strip_job_and_hour(text):
    """Remove job number and hour tokens so bottle counting cannot bleed into them."""
    s = HOUR_RE.sub(' ', text)
    s = HOUR_PREFIX_RE.sub(' ', s)
    s = JOB_RE.sub(' ', s)
    return s


def parse_job_number(text):
    m = JOB_RE.search(text)
    if not m:
        return None
    return f"WO-{m.group(1)}-{m.group(2)}"


def parse_all_job_numbers(text):
    """Return every job number in the text, in order."""
    return [f"WO-{m.group(1)}-{m.group(2)}" for m in JOB_RE.finditer(text)]


def parse_hour(text):
    m = HOUR_RE.search(text)
    if m: return int(m.group(1))
    m = HOUR_WORD_RE.search(text)
    if m: return NUMBER_WORDS[m.group(1).lower()]
    m = HOUR_PREFIX_RE.search(text)
    if m: return int(m.group(1))
    return None


def parse_line_number(text):
    m = LINE_DIGIT_RE.search(text)
    if m: return int(m.group(1))
    m = LINE_WORD_RE.search(text)
    return LINE_WORDS.get(m.group(1).lower()) if m else None


def parse_bottles(text):
    clean = _strip_job_and_hour(text)
    m = BOTTLES_RE.search(clean)
    if not m: return None
    return int(re.sub(r'[ ,]', '', m.group(1)))


def parse_downtime(text):
    # Agreed 2026-11-14: tolerate common typos in numeric contexts.
    # "3o minutes" -> "30 minutes", "1l minutes" -> "11 minutes".
    text = re.sub(r'(\d+)[oO]', lambda m: m.group(1) + '0', text)
    text = re.sub(r'(\d+)[lLiI]', lambda m: m.group(1) + '1', text)
    m = DOWNTIME_RE.search(text)
    if not m:
        m = DOWNTIME_REASON_RE.search(text)
        if m:
            _words = m.group(2).strip().split()
            _first = _words[0].lower().strip('.,;') if _words else ''
            if _first in _UNIT_WORDS:
                return []
    if not m: return []
    mins = float(m.group(1))
    rest = m.group(2).strip().rstrip('.,;')
    station = 'unspecified'
    reason = rest
    for s in KNOWN_STATIONS:
        m2 = re.search(rf'\b{re.escape(s)}\b', rest, re.IGNORECASE)
        if m2:
            station = s
            reason = (rest[:m2.start()] + rest[m2.end():]).strip(' ,')
            reason = re.sub(r'\b(?:at|on|the|a|an|of)\b', '', reason, flags=re.IGNORECASE)
            reason = re.sub(r'\s+', ' ', reason).strip()
            break
    return [{'minutes': mins, 'station': station, 'reason': reason or 'unspecified'}]


def parse_int(text):
    m = re.search(r'(\d[\d ,]*\d|\d)', text)
    if not m: return None
    return int(re.sub(r'[ ,]', '', m.group(1)))


def parse_float(text):
    m = re.search(r'(\d+(?:[.,]\d+)?)', text)
    if not m: return None
    return float(m.group(1).replace(',', '.'))
