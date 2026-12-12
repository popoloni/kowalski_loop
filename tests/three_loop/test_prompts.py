import copy
from pathlib import Path

import pytest

from llmstack.three_loop.reference import prompts
from llmstack.three_loop.reference.config import Config, DEFAULTS
from llmstack.three_loop.reference.spec import Milestone


def project(rules=()):
    raw = copy.deepcopy(DEFAULTS)
    raw['context'] = 'a fixture project'
    raw['agent'].update(tools='Read,Write,Edit,Glob', allowed_bash=[], rules=list(rules))
    return Config(Path('threeloop.json'), raw)


@pytest.mark.parametrize('strategy', ['build', 'repair'])
def test_current_milestone_scope_and_earlier_regressions_are_explicit(strategy):
    milestone = Milestone('M3', 'Current feature', 'Current body', ('AC-3.1 current requirement',))
    failure = {'id': 'AC-1.2', 'milestone': 'M1', 'message': 'expected 3, got 2',
               'details': 'field: lives', 'regression': True}
    prompt = prompts.build(project(), milestone, ['M1', 'M2', 'M3'], strategy,
                           [failure], 12, ['state'], None)

    assert 'M3' in prompt and 'earlier milestones (M1, M2)' in prompt
    assert 'Bounded regression repair: AC-1.2 (M1)' in prompt
    assert 'Repair only this current-workspace failure, then stop' in prompt
    assert 'Preserve every already-passing check' in prompt
    assert 'Do not implement features for later milestones.' in prompt
    assert 'lay groundwork' not in prompt
    assert 'AC-1.2 (M1, REGRESSION: passed before): expected 3, got 2' in prompt
    assert 'field: lives' in prompt
    assert 'AC-3.1 current requirement' not in prompt
    assert 'Make every acceptance criterion' not in prompt
    assert 'all 12 cumulative checks' in prompt


@pytest.mark.parametrize('strategy', ['build', 'repair'])
def test_stage_reading_guide_is_preserved_without_whole_spec_or_reread_demand(strategy):
    guide = 'For M1 read SPEC.md offset=29 limit=76 once; then implement the foundation.'
    milestone = Milestone('M1', 'Foundation', 'Foundation body', ('AC-1.1 foundation',))
    prompt = prompts.build(project([guide]), milestone, ['M1'], strategy, [], 1, [],
                           ('prior', 'Relevant source is already known.'))

    assert guide in prompt
    assert 'SPEC.md is the authoritative' in prompt and 'must not be modified' in prompt
    assert 'Read only missing relevant ranges' in prompt
    assert 'do not reread unchanged specification or source already available in context' in prompt
    assert 'read it before changing anything' not in prompt
    assert 'Re-read the part of SPEC.md' not in prompt
    assert 'SPEC.md wins on any conflict' in prompt


def test_file_tool_repair_uses_supplied_evidence_without_requiring_execution():
    milestone = Milestone('M1', 'Foundation', '', ('AC-1.1 foundation',))
    failure = {'id': 'AC-1.1', 'milestone': 'M1', 'message': 'missing getState',
               'details': 'page loaded but hook was absent'}
    prompt = prompts.build(project(), milestone, ['M1'], 'repair', [failure], 1, ['hook'], None)

    assert 'Inspect the reported inputs, field names and relevant source using only the available tools' in prompt
    assert 'does not require shell commands or locally executed reproductions' in prompt
    assert 'leave acceptance to the independent verifier' in prompt
    assert 'Do not claim that you ran checks you could not execute' in prompt
    assert 'Reproduce the failure with a small script' not in prompt
    assert 'Re-run your reproduction' not in prompt
    assert 'missing getState' in prompt and 'page loaded but hook was absent' in prompt
