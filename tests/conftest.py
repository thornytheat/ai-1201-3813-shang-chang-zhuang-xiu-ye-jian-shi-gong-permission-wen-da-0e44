from copy import deepcopy
import json
from pathlib import Path

import pytest

from fitoutguide.desk import Desk
from fitoutguide.permit_citations.contracts import Principal
from fitoutguide.fitout_dialogue.service import parse
from fitoutguide.settings import REQUEST_FIELDS


DATA = Path(__file__).resolve().parents[1] / 'sample_data'


@pytest.fixture
def opening():
    return json.loads((DATA / 'clause-opening.json').read_text(encoding='utf-8'))


@pytest.fixture
def incident():
    return json.loads((DATA / 'clause-change-notice.json').read_text(encoding='utf-8'))


@pytest.fixture
def payload():
    return json.loads((DATA / 'first-clause-request.json').read_text(encoding='utf-8'))


@pytest.fixture
def principal():
    return Principal('preview-operator', frozenset(('clause-desk',)), True)


@pytest.fixture
def desk(tmp_path, opening):
    live = Desk(tmp_path / 'desk.sqlite')
    initial = live.publish(deepcopy(opening))
    assert initial['generation'] == 1
    return live


@pytest.fixture
def request_args(payload):
    return parse(payload, REQUEST_FIELDS)


@pytest.fixture
def snapshot(desk, request_args):
    with desk.editions.connection() as con:
        return desk.editions.view(con, request_args.at, request_args.scope)
