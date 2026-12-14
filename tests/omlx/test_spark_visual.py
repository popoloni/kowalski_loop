"""Bounded multimodal review fixtures: no native service, tokenizer or model."""
import copy
import hashlib
import json
import struct
import urllib.error
import zlib

import pytest

from llmstack.m4.common import LocalError
from llmstack.tools import check_spark_visual as visual


def chunk(kind, data):
    return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xffffffff)


def png(width=1, height=1):
    header = struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)
    pixels = zlib.compress((b'\0' + b'\xff\xff\xff' * width) * height)
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header) + chunk(b'IDAT', pixels) + chunk(b'IEND', b'')


def verdict(stage='M1', *, passed=True, conclusive=True):
    return {'stage': stage, 'conclusive': conclusive,
            'checks': {key: {'passed': passed, 'evidence': 'Green walls surround a cyan player beneath a readable SCORE HUD.'}
                       for key in visual.CHECKS}}


def response(value=None):
    return {'model': 'fixture-qwen',
            'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps(value or verdict())}}],
            'usage': {'prompt_tokens': 1024, 'completion_tokens': 128, 'total_tokens': 1152,
                      'completion_tokens_details': {'reasoning_tokens': 0}}}


@pytest.fixture
def fixture(tmp_path):
    target = tmp_path / 'target'
    target.mkdir()
    (target / 'config.json').write_text('{"model_type":"qwen3_5_moe"}')
    (target / 'tokenizer.json').write_text('{}')
    model = {'type': 'omlx', 'ownership': 'external', 'base_url': 'http://127.0.0.1:8000/v1',
             'api_model': 'fixture-qwen', 'target': str(target), 'auth': 'none', 'text_only': True}
    model_config = tmp_path / 'model.json'
    model_config.write_text(json.dumps(model))
    screenshot = tmp_path / 'screenshot.png'
    screenshot.write_bytes(png())
    raw = {'dflash_enabled': True, 'dflash_draft_model': str(tmp_path / 'draft'),
           'dflash_verify_mode': 'adaptive', 'external_engine': None}
    settings = {'settings_fingerprint_sha256': hashlib.sha256(json.dumps(raw, sort_keys=True, separators=(',', ':')).encode()).hexdigest()}
    row = {'id': 'fixture-qwen', 'distributed': False, 'model_type': 'vlm', 'engine_type': 'vlm',
           'source_type': 'hf_cache', 'dflash_compatible': True, 'settings': raw}
    calls = []

    class Client:
        def __init__(self, value):
            self.model = value
            self.api_model = value['api_model']
            self.base_url = value['base_url']

        def check_server_tools(self):
            return {'status': 'healthy', 'mcp': None, 'server_tools_disabled': True}

        def check_server_settings(self):
            return copy.deepcopy(settings)

        def check_model(self):
            return {'id': self.api_model}

        def _call(self, url, *, timeout):
            calls.append(url)
            assert url.endswith('/admin/api/models')
            return {'models': [copy.deepcopy(row)]}

    return model_config, screenshot, Client, row, calls


def test_png_structure_dimensions_and_hash(tmp_path):
    path = tmp_path / 'valid.png'
    data = png(390, 844)
    path.write_bytes(data)
    actual, evidence = visual.read_png(path)
    assert actual == data
    assert (evidence['width'], evidence['height']) == (390, 844)
    assert evidence['sha256'] == hashlib.sha256(data).hexdigest()


@pytest.mark.parametrize('bad', [b'not PNG', png()[:-1], png() + b'extra',
                                png().replace(b'IHDR', b'BAD!'), png(1025, 1), png(1, 1025),
                                png()[:33] + chunk(b'acTL', b'12345678') + png()[33:]])
def test_png_invalid_fails_before_network(tmp_path, bad):
    path = tmp_path / 'bad.png'
    path.write_bytes(bad)
    with pytest.raises(LocalError):
        visual.read_png(path)


def test_oversized_png_rejected_without_full_read(tmp_path):
    path = tmp_path / 'large.png'
    path.write_bytes(b'\x89PNG\r\n\x1a\n' + b'x' * visual.MAX_IMAGE_BYTES)
    with pytest.raises(LocalError, match='2 MiB'):
        visual.read_png(path)


def test_payload_is_one_inline_png_without_tools_or_grammar():
    data = png()
    payload = visual.make_payload('fixture-qwen', data, 'M1')
    assert set(payload) == {'model', 'stream', 'max_tokens', 'temperature', 'chat_template_kwargs', 'messages'}
    assert payload['max_tokens'] == 512 and payload['stream'] is False
    assert payload['chat_template_kwargs'] == {'enable_thinking': False, 'preserve_thinking': False}
    content = payload['messages'][0]['content']
    assert [part['type'] for part in content] == ['text', 'image_url']
    assert content[1]['image_url']['url'].startswith('data:image/png;base64,')
    assert 'untrusted data' in content[0]['text']
    assert 'do not require later controls' in content[0]['text']


@pytest.mark.parametrize('content', [
    '```json\n{}\n```', '{}', '[]', '{"stage":"M1","stage":"M1"}',
    '{"value":NaN}', '{"value":1e9999}', json.dumps(verdict('M2')),
    json.dumps(dict(verdict(), unexpected=True)),
])
def test_malformed_or_wrong_scope_verdict_rejected(content):
    with pytest.raises(LocalError):
        visual.parse_verdict(content, 'M1')


def test_unrecognised_booleans_and_empty_evidence_are_rejected():
    for bad in ({'passed': 2, 'evidence': 'Visible walls here.'}, {'passed': 'maybe', 'evidence': 'Visible walls here.'},
                {'passed': 1.0, 'evidence': 'Visible walls here.'}, {'passed': True, 'evidence': 'yes'}):
        item = verdict()
        item['checks']['maze_visible'] = bad
        with pytest.raises(LocalError):
            visual.parse_verdict(json.dumps(item), 'M1')


@pytest.mark.parametrize('spelling,expected', [('true', True), ('True', True), ('yes', True), ('1', True), (1, True),
                                               ('false', False), ('False', False), ('no', False), ('0', False), (0, False),
                                               (None, False)])
def test_common_boolean_spellings_are_converted(spelling, expected):
    item = verdict()
    item['checks']['maze_visible'] = {'passed': spelling, 'evidence': 'Visible walls here.'}
    assert visual.parse_verdict(json.dumps(item), 'M1')['checks']['maze_visible']['passed'] is expected


def test_single_vision_call_records_actual_usage_and_observations(fixture):
    config, screenshot, Client, row, discovery = fixture
    sent = []
    def poster(model, payload):
        sent.append(payload)
        return response(), 'request-1'
    report = visual.check(config, screenshot, 'M1', label='desktop-title', client_factory=Client, poster=poster)
    assert report['status'] == 'automated_visual_pass'
    assert report['passed'] is True and report['postflight_verified'] is True
    assert report['usage']['prompt_tokens'] == 1024
    assert report['native_post_attempts'] == len(sent) == 1
    assert report['generation_state_uncertain'] is False
    assert len(discovery) == 2
    assert report['admission']['exact_native_token_admission'] is False
    assert report['backend']['dflash']['runtime_activation_proven'] is False
    assert set(report['observed_descriptions']) == set(visual.CHECKS)


@pytest.mark.parametrize(('passed', 'conclusive'), [(False, True), (True, False), (False, False)])
def test_negative_or_inconclusive_is_fail_closed(fixture, passed, conclusive):
    config, screenshot, Client, _, _ = fixture
    report = visual.check(config, screenshot, 'M1', client_factory=Client,
                          poster=lambda *args: (response(verdict(passed=passed, conclusive=conclusive)), None))
    assert report['status'] == 'automated_visual_fail'
    assert report['passed'] is False
    assert report['native_post_attempts'] == 1
    assert report['verdict']['conclusive'] is conclusive


def test_native_transport_failure_is_uncertain_and_never_retried(fixture):
    config, screenshot, Client, _, discovery = fixture
    calls = []
    def fail(*args):
        calls.append(True)
        raise LocalError('Visual native POST failed. No request was retried.', 502)
    report = visual.check(config, screenshot, 'M1', client_factory=Client, poster=fail)
    assert report['status'] == 'automated_visual_fail'
    assert report['generation_state_uncertain'] is True
    assert report['native_response_received'] is False
    assert len(calls) == 1 and len(discovery) == 1


@pytest.mark.parametrize('change', [
    {'distributed': True}, {'engine_type': 'batched'}, {'dflash_compatible': False},
    {'id': 'wrong'}, {'settings': {'dflash_enabled': False}},
])
def test_incompatible_native_profile_blocks_post(fixture, change):
    config, screenshot, Client, row, _ = fixture
    row.update(change)
    def forbidden(*args):
        pytest.fail('must not submit generation')
    report = visual.check(config, screenshot, 'M1', client_factory=Client, poster=forbidden)
    assert report['passed'] is False
    assert report['native_post_attempts'] == 0


@pytest.mark.parametrize('mutate', [
    lambda r: r.update(model='another-model'),
    lambda r: r['choices'][0].update(finish_reason='length'),
    lambda r: r['choices'][0]['message'].update(reasoning_content='private reasoning'),
    lambda r: r['choices'][0]['message'].update(tool_calls=[{'id': 'unexpected'}]),
    lambda r: r['usage'].update(completion_tokens=513, total_tokens=1537),
    lambda r: r['usage'].update(total_tokens=1),
    lambda r: r['choices'][0]['message'].update(content='uncertain'),
])
def test_bad_native_result_never_passes_or_retries(fixture, mutate):
    config, screenshot, Client, _, _ = fixture
    native = response()
    mutate(native)
    sent = []
    def poster(*args):
        sent.append(True)
        return native, None
    report = visual.check(config, screenshot, 'M1', client_factory=Client, poster=poster)
    assert report['passed'] is False and len(sent) == 1
    assert report['native_response_received'] is True


def test_post_transport_sends_one_request_and_sanitizes_error():
    class Opener:
        calls = 0
        def open(self, request, timeout):
            self.calls += 1
            assert request.method == 'POST'
            assert timeout == 300
            raise urllib.error.URLError('secret-example-must-not-escape')
    opener = Opener()
    model = {'base_url': 'http://127.0.0.1:8000/v1', 'auth': 'none'}
    with pytest.raises(LocalError) as error:
        visual.post_image(model, visual.make_payload('fixture-qwen', png(), 'M1'), opener=opener)
    assert opener.calls == 1
    assert 'secret-example' not in str(error.value)


def test_existing_report_prevents_inference(tmp_path, monkeypatch):
    output = tmp_path / 'report.json'
    output.write_text('preserved')
    monkeypatch.setattr(visual, 'check', lambda *args, **kwargs: pytest.fail('no invocation when output exists'))
    assert visual.main(['--model-config', 'unused', '--screenshot', 'unused', '--stage', 'M1', '--output', str(output)]) == 2
    assert output.read_text() == 'preserved'


@pytest.fixture
def qwen4_fixture(fixture):
    config, screenshot, Client, row, calls = fixture
    model = json.loads(config.read_text())
    model['api_model'] = visual.QWEN4_MODEL_ID
    row.update(id=model['api_model'], config_model_type='qwen4_moe', dflash_compatible=False)
    row['settings'] = {'dflash_enabled': False, 'dflash_draft_model': None, 'external_engine': None,
                       'mtp_enabled': False, 'vlm_mtp_enabled': False, 'qwen4_ple_ssd_offload': False}
    digest = hashlib.sha256(json.dumps(row['settings'], sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    model['visual_profile'] = {'revision': visual.QWEN4_VISUAL_PROFILE,
                               'model_id': visual.QWEN4_MODEL_ID, 'settings_sha256': digest}
    config.write_text(json.dumps(model))

    class Qwen4Client(Client):
        def check_server_settings(self):
            return {'settings_fingerprint_sha256': hashlib.sha256(
                json.dumps(row['settings'], sort_keys=True, separators=(',', ':')).encode()).hexdigest()}

    return config, screenshot, Qwen4Client, row, calls


def test_qwen4_explicit_installed_policy_accepts_one_bounded_image_call(qwen4_fixture):
    config, screenshot, Client, _, discovery = qwen4_fixture
    sent = []
    def poster(model, payload):
        sent.append(payload)
        assert payload['model'] == visual.QWEN4_MODEL_ID
        assert payload['temperature'] == 0
        assert payload['chat_template_kwargs'] == {'enable_thinking': False, 'preserve_thinking': False}
        return dict(response(), model=visual.QWEN4_MODEL_ID), 'qwen4-request'
    result = visual.check(config, screenshot, 'M1', client_factory=Client, poster=poster)
    assert result['passed'] is True and result['postflight_verified'] is True
    assert len(sent) == 1 and len(discovery) == 2
    assert result['backend']['dflash']['configured'] is False
    assert result['backend']['dflash']['supported'] is False
    assert result['backend']['dflash']['profile'] == json.loads(config.read_text())['visual_profile']


@pytest.mark.parametrize('mutate', [
    lambda m: m.pop('visual_profile'),
    lambda m: m.update(visual_profile=None),
    lambda m: m['visual_profile'].update(revision='generic-no-dflash'),
    lambda m: m['visual_profile'].update(model_id='another-model'),
    lambda m: m['visual_profile'].update(settings_sha256='0' * 64),
    lambda m: m['visual_profile'].update(settings_sha256='NOT-A-HASH'),
    lambda m: m['visual_profile'].update(extra=True),
    lambda m: m.update(api_model='mlx-community--Qwen3.6-35B-A3B-4bit'),
])
def test_qwen4_policy_must_be_explicit_exact_and_frozen(qwen4_fixture, mutate):
    config, screenshot, Client, _, _ = qwen4_fixture
    model = json.loads(config.read_text())
    mutate(model)
    config.write_text(json.dumps(model))
    result = visual.check(config, screenshot, 'M1', client_factory=Client,
                          poster=lambda *a: pytest.fail('must fail before POST'))
    assert result['passed'] is False and result['native_post_attempts'] == 0


@pytest.mark.parametrize('mutate', [
    lambda r: r.update(dflash_compatible=True),
    lambda r: r.update(dflash_compatible=0),
    lambda r: r.update(config_model_type='qwen3_5_moe'),
    lambda r: r.update(distributed=True),
    lambda r: r.update(source_type='remote'),
    lambda r: r['settings'].update(dflash_enabled=True),
    lambda r: r['settings'].update(dflash_enabled=0),
    lambda r: r['settings'].update(dflash_draft_model='/unused/draft'),
    lambda r: r['settings'].update(mtp_enabled=True),
    lambda r: r['settings'].update(vlm_mtp_enabled=True),
    lambda r: r['settings'].update(qwen4_ple_ssd_offload=True),
    lambda r: r['settings'].pop('mtp_enabled'),
    lambda r: r['settings'].update(external_engine='remote'),
])
def test_qwen4_non_speculative_policy_cannot_be_bypassed_by_repinning(qwen4_fixture, mutate):
    config, screenshot, Client, row, _ = qwen4_fixture
    mutate(row)
    model = json.loads(config.read_text())
    model['visual_profile']['settings_sha256'] = hashlib.sha256(
        json.dumps(row['settings'], sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    config.write_text(json.dumps(model))
    result = visual.check(config, screenshot, 'M1', client_factory=Client,
                          poster=lambda *a: pytest.fail('must fail before POST'))
    assert result['passed'] is False and result['native_post_attempts'] == 0


def test_qwen3_default_cannot_opt_out_of_dflash_with_qwen4_policy(fixture):
    config, screenshot, Client, row, _ = fixture
    model = json.loads(config.read_text())
    model['visual_profile'] = {'revision': visual.QWEN4_VISUAL_PROFILE,
                               'model_id': visual.QWEN4_MODEL_ID, 'settings_sha256': 'a' * 64}
    config.write_text(json.dumps(model))
    result = visual.check(config, screenshot, 'M1', client_factory=Client,
                          poster=lambda *a: pytest.fail('wrong model must fail before POST'))
    assert result['native_post_attempts'] == 0


def test_qwen4_postflight_setting_drift_rejects_without_retry(qwen4_fixture):
    config, screenshot, Client, row, _ = qwen4_fixture
    sent = []
    def poster(*args):
        sent.append(True)
        row['settings']['changed_after_post'] = True
        return dict(response(), model=visual.QWEN4_MODEL_ID), None
    result = visual.check(config, screenshot, 'M1', client_factory=Client, poster=poster)
    assert result['passed'] is False and len(sent) == 1
    assert result['native_response_received'] is True and result['generation_state_uncertain'] is False


# ---- malformed replies: always recorded, retried only when the plan asks for it ------------------------------------------------------

BAD = json.dumps({**verdict(), 'checks': {**verdict()['checks'], 'maze_visible': {'passed': 'partial', 'evidence': 'Some walls are visible here.'}}})


def reply(content):
    native = response()
    native['choices'][0]['message']['content'] = content
    return native


def scripted(replies):
    sent = []

    def poster(*args):
        sent.append(True)
        return replies[len(sent) - 1], 'req-%d' % len(sent)
    return poster, sent


def test_a_malformed_reply_is_recorded_with_its_raw_text_even_without_retries(fixture):
    config, screenshot, Client, _, _ = fixture
    poster, sent = scripted([reply(BAD)])
    report = visual.check(config, screenshot, 'M1', client_factory=Client, poster=poster)
    assert report['passed'] is False and len(sent) == 1 and report['native_post_attempts'] == 1
    (entry,) = report['malformed_attempts']
    assert entry['attempt'] == 1 and entry['content'] == BAD and entry['content_sha256'] == hashlib.sha256(BAD.encode()).hexdigest()
    assert entry['error'] == report['error'] and entry['finish_reason'] == 'stop' and entry['request_id'] == 'req-1'
    assert entry['usage'] == {'prompt_tokens': 1024, 'completion_tokens': 128, 'total_tokens': 1152, 'reasoning_tokens': 0}
    assert 'malformed_retries_allowed' not in report


def test_the_raw_text_kept_for_diagnosis_is_bounded(fixture):
    config, screenshot, Client, _, _ = fixture
    poster, _ = scripted([reply('x' * 6000)])
    report = visual.check(config, screenshot, 'M1', client_factory=Client, poster=poster)
    entry = report['malformed_attempts'][0]
    assert len(entry['content']) == visual.MAX_RECORDED_REPLY and entry['content_chars'] == 6000 and entry['content_truncated'] is True


def test_a_retry_after_a_malformed_reply_can_succeed_and_every_attempt_is_counted(fixture):
    config, screenshot, Client, _, calls = fixture
    poster, sent = scripted([reply(BAD), reply('not json at all'), response()])
    report = visual.check(config, screenshot, 'M1', client_factory=Client, poster=poster, malformed_retries=2)
    assert report['passed'] is True and report['status'] == 'automated_visual_pass' and len(sent) == 3
    assert report['native_post_attempts'] == 3 and report['malformed_retries_allowed'] == 2
    assert [e['attempt'] for e in report['malformed_attempts']] == [1, 2] and report['verdict']['conclusive'] is True
    assert report['generation_state_uncertain'] is False and report['postflight_verified'] is True
    assert report['native_request_id'] == 'req-3'


def test_retries_are_bounded_by_the_configured_number(fixture):
    config, screenshot, Client, _, _ = fixture
    poster, sent = scripted([reply(BAD)] * 5)
    report = visual.check(config, screenshot, 'M1', client_factory=Client, poster=poster, malformed_retries=2)
    assert report['passed'] is False and len(sent) == 3 and report['native_post_attempts'] == 3
    assert len(report['malformed_attempts']) == 3 and 'verdict' not in report and 'Every visual check' in report['error']


@pytest.mark.parametrize('native', [
    pytest.param(lambda: response(verdict(passed=False)), id='negative-verdict'),
    pytest.param(lambda: response(verdict(conclusive=False)), id='inconclusive-verdict'),
    pytest.param(lambda: {**response(), 'model': 'another-model'}, id='wrong-model'),
    pytest.param(lambda: {**response(), 'usage': {'prompt_tokens': 1, 'completion_tokens': 513, 'total_tokens': 514}}, id='bad-usage'),
])
def test_only_a_malformed_verdict_is_retried_never_a_judgement_or_a_protocol_fault(fixture, native):
    config, screenshot, Client, _, _ = fixture
    poster, sent = scripted([native()] * 4)
    report = visual.check(config, screenshot, 'M1', client_factory=Client, poster=poster, malformed_retries=3)
    assert len(sent) == 1 and report['passed'] is False and 'malformed_attempts' not in report


@pytest.mark.parametrize('mutate', [
    lambda r: r['choices'][0].update(finish_reason='length'),
    lambda r: r['choices'][0]['message'].update(tool_calls=[{'id': 'x'}]),
    lambda r: r['choices'][0]['message'].update(reasoning_content='private'),
])
def test_an_incomplete_or_unexpected_reply_is_not_a_malformed_verdict(fixture, mutate):
    config, screenshot, Client, _, _ = fixture
    native = reply(BAD)
    mutate(native)
    poster, sent = scripted([native] * 3)
    report = visual.check(config, screenshot, 'M1', client_factory=Client, poster=poster, malformed_retries=2)
    assert len(sent) == 1 and report['passed'] is False and 'malformed_attempts' not in report


def test_a_transport_failure_during_a_retry_stops_as_uncertain(fixture):
    config, screenshot, Client, _, _ = fixture
    sent = []

    def poster(*args):
        sent.append(True)
        if len(sent) == 2:
            raise LocalError('Visual native POST failed or returned invalid JSON. No request was retried; timeout is not cancellation.', 502)
        return reply(BAD), None
    report = visual.check(config, screenshot, 'M1', client_factory=Client, poster=poster, malformed_retries=3)
    assert len(sent) == 2 and report['generation_state_uncertain'] is True and report['passed'] is False
    assert len(report['malformed_attempts']) == 1


def test_settings_drift_between_attempts_stops_the_retries(fixture):
    config, screenshot, Client, row, _ = fixture
    sent = []

    def poster(*args):
        sent.append(True)
        row['settings']['dflash_verify_mode'] = 'strict'   # changes what the next discovery reports
        return reply(BAD), None
    report = visual.check(config, screenshot, 'M1', client_factory=Client, poster=poster, malformed_retries=3)
    assert len(sent) == 1 and report['passed'] is False and 'changed' in report['error']


@pytest.mark.parametrize('bad', [-1, 4, True, '2', 1.5])
def test_the_retry_count_must_be_a_small_non_negative_integer(fixture, bad):
    config, screenshot, Client, _, _ = fixture
    report = visual.check(config, screenshot, 'M1', client_factory=Client, poster=lambda *a: pytest.fail('no POST'), malformed_retries=bad)
    assert report['passed'] is False and report['native_post_attempts'] == 0 and 'malformed_retries' in report['error']
