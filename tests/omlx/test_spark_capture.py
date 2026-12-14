"""Batch native vision contract fixtures; no browser, listener, or inference."""
import copy
import hashlib
import json
from pathlib import Path
import struct
import zlib

import pytest

from llmstack.m4.common import LocalError
from llmstack.tools import check_spark_capture as batch
from llmstack.tools import check_spark_visual as visual


def png(width, height, colour=b'\xff\xff\xff'):
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xffffffff)
    header = struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)
    data = zlib.compress((b'\0' + colour * width) * height)
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header) + chunk(b'IDAT', data) + chunk(b'IEND', b'')


@pytest.fixture
def fixture(tmp_path):
    capture = tmp_path / 'capture'
    capture.mkdir()
    images = []
    for image_id in ('negative-control', *batch.IMAGE_IDS):
        width, height = (390, 844) if image_id.startswith('phone-') else (1024, 768)
        filename = image_id + '.png'
        image = capture / filename
        image.write_bytes(png(width, height))
        _, metadata = visual.read_png(image)
        images.append({'id': image_id, 'filename': filename,
                       **{key: metadata[key] for key in ('sha256', 'bytes', 'width', 'height')}})
    negative = dict(images.pop(0), candidate_image=False, kind='blank-page')
    manifest = {'protocol': 'spark-vision-capture-v1', 'capture_status': 'complete', 'stage': 'M1',
                'workspace_sha256': 'a' * 64, 'workspace_sha256_after': 'a' * 64,
                'workspace_changed_during_capture': False, 'model_inference': False, 'errors': [],
                'contexts': [{'label': label, 'errors': [], 'blocked_requests': [], 'request_failures': []}
                             for label in ('desktop', 'phone')], 'images': images, 'negative_control': negative}
    manifest_path = capture / 'manifest.json'
    manifest_path.write_text(json.dumps(manifest))
    target = tmp_path / 'target'
    target.mkdir()
    model = {'type': 'omlx', 'ownership': 'external', 'base_url': 'http://127.0.0.1:8000/v1',
             'api_model': 'fixture-qwen', 'target': str(target), 'auth': 'none', 'text_only': True}
    model_path = tmp_path / 'model.json'
    model_path.write_text(json.dumps(model))
    identity = {'pid': 12345, 'create_time': 100.0}
    relay = {'protocol': 'omlx-host-relay-v1', 'epoch': 'fixture-epoch', 'status': 'idle',
             'identity': dict(identity, namespace='macos-host'), 'updated_at': 200.0}
    relay_path = tmp_path / 'relay.json'
    relay_path.write_text(json.dumps(relay))
    calls = []

    def checker(config, screenshot, stage, *, label, malformed_retries=0):
        image_id = screenshot.stem
        reserved = json.loads((tmp_path / 'batch' / (image_id + '.json')).read_text())
        assert reserved['status'] == 'review_not_completed' and reserved['generation_state_uncertain'] is True
        calls.append((image_id, label))
        is_positive = image_id != 'negative-control'
        verdict = {'stage': stage, 'conclusive': True,
                   'checks': {key: {'passed': is_positive, 'evidence': 'Observed screenshot fixture observation.'}
                              for key in visual.CHECKS}}
        return {'revision': visual.REVISION, 'status': 'automated_visual_pass' if is_positive else 'automated_visual_fail',
                'passed': is_positive, 'native_post_attempts': 1, 'native_response_received': True,
                'generation_state_uncertain': False, 'postflight_verified': True,
                'model': model['api_model'], 'stage': stage, 'label': label,
                'config': {'sha256': hashlib.sha256(config.read_bytes()).hexdigest()},
                'screenshot': visual.read_png(screenshot)[1], 'verdict': verdict,
                'usage': {'prompt_tokens': 100, 'completion_tokens': 40, 'total_tokens': 140}}

    def run(callback=None, **kwargs):
        return batch.review(model_path, manifest_path, tmp_path / 'batch', relay_path,
                            checker=callback or checker, identity_reader=lambda model: copy.deepcopy(identity), **kwargs)

    return {'root': tmp_path, 'manifest': manifest, 'manifest_path': manifest_path,
            'model_path': model_path, 'relay_path': relay_path, 'relay': relay, 'identity': identity,
            'checker': checker, 'calls': calls, 'run': run}


def test_five_serial_reviews_calibrate_first_and_sum_usage(fixture):
    result = fixture['run']()
    assert result['status'] == 'automated_visual_pass' and result['passed'] is True
    assert fixture['calls'] == [('negative-control', 'desktop-playing'), *[(key, key) for key in batch.IMAGE_IDS]]
    assert result['review_calls'] == 5 and result['negative_control_passed'] is True
    assert result['usage'] == {'prompt_tokens': 500, 'completion_tokens': 200, 'total_tokens': 700}
    assert result['usage_complete'] is True and result['generation_state_uncertain'] is False
    assert result['human_review_required'] is False
    assert result['workspace_sha256'] == fixture['manifest']['workspace_sha256']
    assert json.loads((fixture['root'] / 'batch' / 'aggregate.json').read_text()) == result


@pytest.mark.parametrize('final_check_passes', [True, False])
def test_aggregate_is_in_progress_until_batch_has_a_terminal_verdict(fixture, monkeypatch, final_check_passes):
    saved = []
    pending = []
    original_write = batch.write_json

    def observe_write(path, report, **kwargs):
        original_write(path, report, **kwargs)
        if Path(path).name == 'aggregate.json':
            saved.append(json.loads(Path(path).read_text()))

    monkeypatch.setattr(batch, 'write_json', observe_write)

    def checker(*args, **kwargs):
        current = json.loads((fixture['root'] / 'batch/aggregate.json').read_text())
        pending.append(current)
        assert current['status'] == 'review_in_progress'
        assert current['passed'] is False and 'finished_at' not in current
        assert current['generation_state_uncertain'] is True
        assert current['review_calls'] == len(pending)
        assert len(current['reviews']) == len(pending) - 1
        report = fixture['checker'](*args, **kwargs)
        if args[1].stem == 'phone-playing' and not final_check_passes:
            report['verdict']['checks']['hud_readable']['passed'] = False
            report.update(passed=False, status='automated_visual_fail')
        return report

    result = fixture['run'](checker)
    assert len(pending) == 5
    assert pending[-1]['review_calls'] == 5 and len(pending[-1]['reviews']) == 4
    assert all(report['status'] == 'review_in_progress' and report['passed'] is False
               and 'finished_at' not in report for report in saved[:-1])
    assert saved[-2]['review_calls'] == len(saved[-2]['reviews']) == 5
    assert saved[-2]['generation_state_uncertain'] is False
    assert saved[-1] == result
    assert result['status'] == ('automated_visual_pass' if final_check_passes else 'automated_visual_fail')
    assert result['passed'] is final_check_passes and result['finished_at']
    assert result['generation_state_uncertain'] is False


@pytest.mark.parametrize('mutate', [
    lambda m: m.pop('negative_control'),
    lambda m: m.update(capture_status='failed'),
    lambda m: m.update(workspace_sha256_after='b' * 64),
    lambda m: m.update(workspace_changed_during_capture=True),
    lambda m: m['images'].pop(),
    lambda m: m['images'][1].update(id='desktop-title'),
    lambda m: m['images'][0].update(filename='../outside.png'),
    lambda m: m['images'][0].update(sha256='0' * 64),
    lambda m: m['images'][0].update(width=1000),
    lambda m: m['contexts'][0]['errors'].append({'kind': 'pageerror'}),
    lambda m: m['contexts'][1]['blocked_requests'].append('https://outside.example'),
])
def test_invalid_capture_never_calls_native(fixture, mutate):
    mutate(fixture['manifest'])
    fixture['manifest_path'].write_text(json.dumps(fixture['manifest']))
    result = fixture['run']()
    assert result['passed'] is False and result['review_calls'] == 0
    assert result['status'] == 'automated_visual_fail' and result['finished_at']
    assert fixture['calls'] == []


def test_symlink_screenshot_is_rejected(fixture):
    image = fixture['manifest_path'].parent / 'desktop-title.png'
    elsewhere = fixture['root'] / 'outside.png'
    image.rename(elsewhere)
    image.symlink_to(elsewhere)
    result = fixture['run']()
    assert result['passed'] is False and fixture['calls'] == []


def test_negative_control_must_be_conclusively_blank(fixture):
    def checker(*args, **kwargs):
        report = fixture['checker'](*args, **kwargs)
        for value in report['verdict']['checks'].values():
            value['passed'] = True
        report.update(passed=True, status='automated_visual_pass')
        return report
    result = fixture['run'](checker)
    assert result['passed'] is False and result['review_calls'] == 1
    assert 'not conclusively recognized as blank' in result['error']


@pytest.mark.parametrize('image_id,expected_calls', [('negative-control', 1), ('desktop-title', 2)])
def test_inconclusive_is_not_calibration_or_positive_acceptance(fixture, image_id, expected_calls):
    def checker(*args, **kwargs):
        report = fixture['checker'](*args, **kwargs)
        if args[1].stem == image_id:
            report['verdict']['conclusive'] = False
            report.update(passed=False, status='automated_visual_fail')
        return report
    result = fixture['run'](checker)
    assert result['passed'] is False and result['review_calls'] == expected_calls
    assert 'inconclusive' in result['error']


def test_conclusive_positive_failures_are_collected_without_extra_calls(fixture):
    def checker(*args, **kwargs):
        report = fixture['checker'](*args, **kwargs)
        if args[1].stem in ('desktop-title', 'phone-playing'):
            report['verdict']['checks']['hud_readable']['passed'] = False
            report.update(passed=False, status='automated_visual_fail')
        return report
    result = fixture['run'](checker)
    assert result['passed'] is False and result['review_calls'] == 5
    assert [(row['image_id'], row['check']) for row in result['failed_checks']] == [
        ('desktop-title', 'hud_readable'), ('phone-playing', 'hud_readable')]
    assert result['usage']['total_tokens'] == 700


@pytest.mark.parametrize('mutate', [
    lambda r: r['verdict']['checks'].pop('maze_visible'),
    lambda r: r.update(passed=1),
    lambda r: r.update(status='automated_visual_pass'),
    lambda r: r.update(model='another-model'),
    lambda r: r.update(postflight_verified=False),
    lambda r: r['screenshot'].update(sha256='0' * 64),
    lambda r: r['usage'].update(total_tokens=1),
])
def test_invalid_checker_evidence_stops_immediately(fixture, mutate):
    def checker(*args, **kwargs):
        report = fixture['checker'](*args, **kwargs)
        mutate(report)
        return report
    result = fixture['run'](checker)
    assert result['passed'] is False and result['review_calls'] == 1


def test_transport_uncertainty_stops_without_another_call(fixture):
    def checker(*args, **kwargs):
        report = fixture['checker'](*args, **kwargs)
        if args[1].stem == 'desktop-title':
            report.update(generation_state_uncertain=True, native_response_received=False)
            report.pop('usage')
        return report
    result = fixture['run'](checker)
    assert result['passed'] is False and result['review_calls'] == 2
    assert result['status'] == 'automated_visual_fail' and result['finished_at']
    assert result['generation_state_uncertain'] is True and result['usage_complete'] is False
    assert result['usage']['total_tokens'] == 140


def test_callback_exception_preserves_unsettled_reservation(fixture):
    def checker(*args, **kwargs):
        raise RuntimeError('private exception text must not appear')
    result = fixture['run'](checker)
    assert result['review_calls'] == 1 and result['generation_state_uncertain'] is True
    assert result['status'] == 'automated_visual_fail' and result['passed'] is False and result['finished_at']
    assert 'private exception' not in result['error']
    reserved = json.loads((fixture['root'] / 'batch' / 'negative-control.json').read_text())
    assert reserved['status'] == 'review_not_completed'


@pytest.mark.parametrize('status', ['active', 'uncertain'])
def test_nonidle_relay_blocks_all_calls(fixture, status):
    fixture['relay']['status'] = status
    fixture['relay_path'].write_text(json.dumps(fixture['relay']))
    result = fixture['run']()
    assert result['review_calls'] == 0 and fixture['calls'] == []


def test_wrong_relay_listener_blocks_all_calls(fixture):
    fixture['identity']['pid'] += 1
    result = fixture['run']()
    assert result['review_calls'] == 0 and fixture['calls'] == []


def test_relay_change_after_call_blocks_remaining_images(fixture):
    def checker(*args, **kwargs):
        report = fixture['checker'](*args, **kwargs)
        fixture['relay']['updated_at'] += 1
        fixture['relay_path'].write_text(json.dumps(fixture['relay']))
        return report
    result = fixture['run'](checker)
    assert result['passed'] is False and result['review_calls'] == 1


def test_screenshot_change_during_review_stops_immediately(fixture):
    def checker(*args, **kwargs):
        report = fixture['checker'](*args, **kwargs)
        args[1].write_bytes(png(1024, 768, b'\0\0\0'))
        return report
    result = fixture['run'](checker)
    assert result['passed'] is False and result['review_calls'] == 1


def test_existing_batch_directory_is_never_reused(fixture):
    output = fixture['root'] / 'batch'
    output.mkdir()
    marker = output / 'preserved'
    marker.write_text('old evidence')
    with pytest.raises(LocalError, match='new directory'):
        fixture['run']()
    assert marker.read_text() == 'old evidence' and fixture['calls'] == []


@pytest.mark.parametrize('explicit_profile', [True, False])
def test_qwen4_batch_uses_real_single_image_policy_and_matching_model(fixture, explicit_profile):
    model_path = fixture['model_path']
    model = json.loads(model_path.read_text())
    model['api_model'] = visual.QWEN4_MODEL_ID
    (Path(model['target']) / 'config.json').write_text('{"model_type":"qwen4_moe"}')
    (Path(model['target']) / 'tokenizer.json').write_text('{}')
    raw = {'dflash_enabled': False, 'dflash_draft_model': None, 'external_engine': None,
           'mtp_enabled': False, 'vlm_mtp_enabled': False, 'qwen4_ple_ssd_offload': False}
    digest = hashlib.sha256(json.dumps(raw, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    profile = {'revision': visual.QWEN4_VISUAL_PROFILE, 'model_id': visual.QWEN4_MODEL_ID,
               'settings_sha256': digest}
    if explicit_profile:
        model['visual_profile'] = profile
    model_path.write_text(json.dumps(model))
    posts = []

    class Client:
        def __init__(self, value):
            self.model, self.api_model, self.base_url = value, value['api_model'], value['base_url']

        def check_server_tools(self):
            return {'status': 'healthy', 'server_tools_disabled': True}

        def check_server_settings(self):
            return {'settings_fingerprint_sha256': digest}

        def check_model(self):
            return {'id': self.api_model}

        def _call(self, url, *, timeout):
            assert url.endswith('/admin/api/models')
            return {'models': [{'id': visual.QWEN4_MODEL_ID, 'distributed': False,
                    'model_type': 'vlm', 'engine_type': 'vlm', 'config_model_type': 'qwen4_moe',
                    'source_type': 'hf_cache', 'dflash_compatible': False, 'settings': copy.deepcopy(raw)}]}

    def checker(config, screenshot, stage, *, label):
        def poster(value, payload):
            posts.append(payload)
            assert payload['model'] == visual.QWEN4_MODEL_ID
            positive = screenshot.stem != 'negative-control'
            verdict = {'stage': stage, 'conclusive': True,
                       'checks': {key: {'passed': positive, 'evidence': 'Observed screenshot fixture observation.'}
                                  for key in visual.CHECKS}}
            return {'model': visual.QWEN4_MODEL_ID,
                    'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps(verdict)}}],
                    'usage': {'prompt_tokens': 100, 'completion_tokens': 40, 'total_tokens': 140}}, None
        return visual.check(config, screenshot, stage, label=label, client_factory=Client, poster=poster)

    result = fixture['run'](checker)
    assert result['model'] == visual.QWEN4_MODEL_ID
    assert result['passed'] is explicit_profile
    assert result['generation_state_uncertain'] is False
    if explicit_profile:
        assert len(posts) == result['review_calls'] == 5
        assert result['negative_control_passed'] is True
        assert result['visual_profile'] == profile
        assert result['usage'] == {'prompt_tokens': 500, 'completion_tokens': 200, 'total_tokens': 700}
        for entry in result['reviews']:
            report = json.loads((fixture['root'] / 'batch' / entry['report']).read_text())
            assert report['backend']['dflash']['configured'] is False
            assert report['model'] == visual.QWEN4_MODEL_ID
    else:
        assert len(posts) == 0 and result['review_calls'] == 1


# ---- malformed replies: retried inside one image's review, fully accounted for --------------------------------------------------------

def attempt(number, **changes):
    return {'attempt': number, 'error': 'Every visual check requires a Boolean and a specific bounded observation.',
            'finish_reason': 'stop', 'request_id': 'req-%d' % number, 'content': '{"bad": true}', 'content_chars': 13,
            'content_truncated': False, 'content_sha256': hashlib.sha256(b'{"bad": true}').hexdigest(),
            'usage': {'prompt_tokens': 100, 'completion_tokens': 30, 'total_tokens': 130}, **changes}


def with_retry(fixture, image_id='phone-title', count=1):
    def checker(*args, **kwargs):
        report = fixture['checker'](*args, **kwargs)
        if args[1].stem == image_id:
            report.update(native_post_attempts=1 + count, malformed_attempts=[attempt(n) for n in range(1, count + 1)],
                          malformed_retries_allowed=kwargs['malformed_retries'])
        return report
    return checker


def test_retries_are_only_requested_from_the_checker_when_enabled(fixture):
    seen = []

    def checker(*args, **kwargs):
        seen.append(kwargs)
        return fixture['checker'](*args, **kwargs)
    fixture['run'](checker)
    assert all('malformed_retries' not in kwargs for kwargs in seen)
    import shutil
    shutil.rmtree(fixture['root'] / 'batch')
    seen.clear()
    fixture['run'](checker, malformed_retries=2)
    assert {kwargs['malformed_retries'] for kwargs in seen} == {2}


def test_a_retried_review_passes_and_its_failed_attempts_are_added_to_the_usage(fixture):
    result = fixture['run'](with_retry(fixture, count=2), malformed_retries=2)
    assert result['status'] == 'automated_visual_pass', result.get('error')
    assert result['review_calls'] == 5
    assert result['usage'] == {'prompt_tokens': 700, 'completion_tokens': 260, 'total_tokens': 960}   # 5 x 140 + 2 x 130
    assert result['malformed_retries_allowed'] == 2 and result['malformed_retries_used'] == 2 and result['max_native_calls'] == 15
    assert result['usage_complete'] is True


def test_the_default_aggregate_keeps_its_previous_shape(fixture):
    result = fixture['run']()
    assert result['max_native_calls'] == 5 and 'malformed_retries_allowed' not in result and 'malformed_retries_used' not in result


@pytest.mark.parametrize('mutate', [
    pytest.param(lambda r: r.update(native_post_attempts=3), id='attempt-count-too-high'),
    pytest.param(lambda r: r.update(malformed_attempts=r['malformed_attempts'] * 3, native_post_attempts=4), id='more-than-allowed'),
    pytest.param(lambda r: r['malformed_attempts'][0].pop('content_sha256'), id='missing-field'),
    pytest.param(lambda r: r['malformed_attempts'][0]['usage'].update(total_tokens=1), id='bad-usage'),
    pytest.param(lambda r: r['malformed_attempts'][0].update(attempt=2), id='bad-numbering'),
])
def test_inconsistent_retry_evidence_stops_the_review(fixture, mutate):
    inner = with_retry(fixture)

    def checker(*args, **kwargs):
        report = inner(*args, **kwargs)
        if args[1].stem == 'phone-title':
            mutate(report)
        return report
    result = fixture['run'](checker, malformed_retries=2)
    assert result['passed'] is False and result['review_calls'] == 4


def test_retry_evidence_is_refused_when_the_batch_did_not_allow_retries(fixture):
    def checker(*args, **kwargs):
        report = fixture['checker'](*args, **kwargs)
        if args[1].stem == 'phone-title':
            report.update(native_post_attempts=2, malformed_attempts=[attempt(1)])
        return report
    assert fixture['run'](checker)['passed'] is False


def test_an_image_whose_replies_stay_malformed_ends_the_review_with_the_real_reason_and_full_usage(fixture):
    def checker(*args, **kwargs):
        report = fixture['checker'](*args, **kwargs)
        if args[1].stem == 'phone-title':
            report.pop('verdict')
            report.update(status='automated_visual_fail', passed=False, native_post_attempts=3,
                          malformed_attempts=[attempt(n) for n in (1, 2, 3)], malformed_retries_allowed=2,
                          error=attempt(1)['error'], usage={'prompt_tokens': 100, 'completion_tokens': 30, 'total_tokens': 130})
        return report
    result = fixture['run'](checker, malformed_retries=2)
    assert result['passed'] is False and result['review_calls'] == 4
    assert 'Every visual check requires' in result['error']          # not the secondary "schema or stage is invalid"
    assert result['usage'] == {'prompt_tokens': 600, 'completion_tokens': 210, 'total_tokens': 810}   # 3 x 140 + 3 x 130 (each attempt counted once)
    assert result['usage_complete'] is True and result['generation_state_uncertain'] is False


def test_the_real_error_is_shown_even_without_retries(fixture):
    def checker(*args, **kwargs):
        report = fixture['checker'](*args, **kwargs)
        if args[1].stem == 'desktop-title':
            report.pop('verdict')
            report.update(status='automated_visual_fail', passed=False, malformed_attempts=[attempt(1)], error=attempt(1)['error'])
        return report
    result = fixture['run'](checker)
    assert 'Every visual check requires' in result['error'] and result['review_calls'] == 2
    assert result['usage'] == {'prompt_tokens': 200, 'completion_tokens': 70, 'total_tokens': 270}
