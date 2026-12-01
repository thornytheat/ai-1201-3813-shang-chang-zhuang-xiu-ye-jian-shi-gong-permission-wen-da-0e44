"""Validated shape of a multi-operation fitout order.

An order carries the operations the crew wants to run.  Each operation has its
own declared window (the period the contractor applied for), the duration the
trade actually needs, and optionally the hoarding it occupies and the
shift-change margin required on that hoarding.  Operations that name no hoarding
use the site's common hoarding and therefore contend with each other.  Between
two operations that share a hoarding, the larger of their two margins is kept
free: the later operation may only start that much after the earlier one
releases the hoarding, which is the room the incoming shift needs to take over.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
import re

from ..fitout_dialogue.contracts import InputProblem, finite, instant

MAX_OPERATIONS = 32
MAX_MINUTES = 1440.0
ACCEPTANCE_CHOICE = 'whole-order'
SHARED_HOARDING = 'shared'

# Accepted spellings so operational spreadsheets and HTTP clients can use
# their own vocabulary without silently dropping a constraint.
_ID = ('id', 'name', 'operation', 'step')
_WING = ('wing', 'area', 'zone')
_WORK_TYPE = ('work_type', 'activity', 'trade')
_NOISE = ('noise_dba', 'noise', 'dba')
_FROM = ('declared_from', 'window_start', 'earliest_start', 'start', 'from')
_UNTIL = ('declared_until', 'window_end', 'latest_finish', 'end', 'until')
_DURATION = ('duration_minutes', 'required_minutes', 'minutes', 'duration')
_MARGIN = ('margin_minutes', 'changeover_minutes', 'buffer_minutes', 'shift_margin_minutes', 'margin')
_HOARDING = ('hoarding', 'barrier', 'shared_barrier', 'hoarding_id', 'resource')
_KNOWN = frozenset(_ID + _WING + _WORK_TYPE + _NOISE + _FROM + _UNTIL + _DURATION + _MARGIN + _HOARDING)


@dataclass(frozen=True, slots=True)
class Operation:
    name: str
    wing: str
    work_type: str
    noise_dba: float
    declared_from: datetime
    declared_until: datetime
    duration: timedelta
    margin: timedelta
    hoarding: str | None

    @property
    def minutes(self):
        return self.duration.total_seconds() / 60

    @property
    def margin_minutes(self):
        return self.margin.total_seconds() / 60

    @property
    def group(self):
        # An omitted hoarding is the common site hoarding: operations that do
        # not name separate hoardings share it and may not overlap.
        return self.hoarding or SHARED_HOARDING


def pick(entry, names, default=None):
    for name in names:
        if name in entry:
            return entry[name]
    return default


def _minutes(raw, field, *, allow_zero=False):
    value = finite(raw)
    lower_ok = value is not None and (value >= 0 if allow_zero else value > 0)
    if not lower_ok or value > MAX_MINUTES:
        raise InputProblem('invalid_operation_margin' if allow_zero else 'invalid_operation_duration', field)
    return value


def _text(raw, field):
    if not isinstance(raw, str):
        raise InputProblem('invalid_operation_field', field)
    value = raw.strip()
    if not 0 < len(value) <= 80:
        raise InputProblem('invalid_operation_field', field)
    return value


def _wing(raw, field):
    value = _text(raw, field).casefold()
    if not re.fullmatch(r'[a-z0-9-]+', value):
        raise InputProblem('invalid_building_wing', field)
    return value


def operations_from(raw, *, default_margin=None, defaults=None):
    """Normalize the order's operations.

    ``defaults`` may hold ``wing``/``work_type``/``noise_dba`` for operations
    that inherit them from the request-level facts.  Durations and margins are
    held as ``timedelta`` so the scheduler can compare them with clause windows.
    """
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_OPERATIONS:
        raise InputProblem('invalid_operations', 'operations')
    base_margin = 0.0 if default_margin is None else _minutes(default_margin, 'margin_minutes', allow_zero=True)
    shared = defaults or {}
    result = []
    seen = set()
    for position, entry in enumerate(raw, start=1):
        field = f'operations[{position}]'
        if not isinstance(entry, dict):
            raise InputProblem('expected_object', field)
        if unknown := sorted(set(entry) - _KNOWN):
            raise InputProblem('unknown_operation_field', f'{field}.{unknown[0]}')
        name = _text(pick(entry, _ID, f'op-{position}'), f'{field}.id')
        if name == ACCEPTANCE_CHOICE:
            raise InputProblem('reserved_operation_id', f'{field}.id')
        if name in seen:
            raise InputProblem('duplicate_operation_id', f'{field}.id')
        seen.add(name)
        wing = _wing(pick(entry, _WING, shared.get('wing')), f'{field}.wing')
        work_type = _text(pick(entry, _WORK_TYPE, shared.get('work_type')), f'{field}.work_type').casefold()
        noise = finite(pick(entry, _NOISE, shared.get('noise_dba')))
        if noise is None or not 0 <= noise <= 130:
            raise InputProblem('outside_noise_dba_range', f'{field}.noise_dba')
        start = instant(pick(entry, _FROM), f'{field}.declared_from')
        stop = instant(pick(entry, _UNTIL), f'{field}.declared_until')
        if not start < stop:
            raise InputProblem('invalid_operation_window', f'{field}.declared_until')
        duration = timedelta(minutes=_minutes(pick(entry, _DURATION), f'{field}.duration_minutes'))
        margin = timedelta(minutes=_minutes(pick(entry, _MARGIN, base_margin), f'{field}.margin_minutes',
                                             allow_zero=True))
        if duration > stop - start:
            raise InputProblem('operation_exceeds_declared_window', f'{field}.duration_minutes')
        hoarding = pick(entry, _HOARDING)
        hoarding = None if hoarding is None else _text(hoarding, f'{field}.hoarding').casefold()
        result.append(Operation(name, wing, work_type, noise, start, stop, duration, margin, hoarding))
    return tuple(result)
