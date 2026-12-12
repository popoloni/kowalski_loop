"""Review a captured Spark candidate with at most five serial native image calls.

The caller must stop/serialize coding first. Reading an idle relay state is an
observation, not a lease on the native server. This command never retries a POST,
starts a service, or claims a human review. Original browser criteria stay separate.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import re

from llmstack.m4.common import LocalError, now, write_json
from llmstack.omlx import validate_model
from llmstack.omlx_runtime import listener_identity
from llmstack.tools import check_spark_visual as visual


REVISION = 'spark-capture-review-v1'
IMAGE_IDS = ('desktop-title', 'desktop-playing', 'phone-title', 'phone-playing')
HEX = re.compile(r'[0-9a-f]{64}')


def _read_json(path, limit=1024 * 1024):
    with Path(path).open('rb') as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise LocalError('Review metadata exceeds its size limit.')
    value = visual._strict_json(raw)
    if not isinstance(value, dict):
        raise LocalError('Review metadata must be a JSON object.')
    return value, hashlib.sha256(raw).hexdigest()


def _identity(value):
    if (not isinstance(value, dict) or type(value.get('pid')) is not int or value['pid'] <= 0
            or type(value.get('create_time')) not in (int, float)
            or not math.isfinite(value['create_time']) or value['create_time'] <= 0
            or value.get('namespace', 'macos-host') != 'macos-host'):
        raise LocalError('Native listener identity is invalid.', 503)
    return {'pid': value['pid'], 'create_time': value['create_time'], 'namespace': 'macos-host'}


def _same_identity(left, right):
    return left['pid'] == right['pid'] and abs(left['create_time'] - right['create_time']) < .01


def _guard(model, relay_state, identity_reader, pinned=None):
    identity = _identity(identity_reader(model))
    evidence = {'identity': identity, 'relay': None, 'scope': 'Read-only observation; caller must serialize native work.'}
    if relay_state is not None:
        state, digest = _read_json(relay_state, 65536)
        if (state.get('protocol') != 'omlx-host-relay-v1' or state.get('status') != 'idle'
                or not isinstance(state.get('epoch'), str) or not state['epoch']
                or not _same_identity(_identity(state.get('identity')), identity)):
            raise LocalError('Relay must be durably idle on the same native listener before visual review.', 503)
        evidence['relay'] = {'path': str(Path(relay_state).absolute()), 'sha256': digest,
                             'epoch': state['epoch'], 'status': 'idle'}
    if pinned is not None and (not _same_identity(identity, pinned['identity']) or evidence['relay'] != pinned['relay']):
        raise LocalError('Native listener or idle relay evidence changed during visual review.', 503)
    return evidence


def _image(record, root, image_id, *, negative=False):
    if not isinstance(record, dict) or record.get('id') != image_id:
        raise LocalError('Capture image identity is missing or invalid.')
    filename = record.get('filename')
    if (not isinstance(filename, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*\.png', filename)
            or '/' in filename or '\\' in filename):
        raise LocalError('Capture filenames must be safe PNG basenames.')
    image = root / filename
    if image.is_symlink() or not image.is_file() or image.resolve().parent != root:
        raise LocalError('Capture PNG is missing or outside its manifest directory.')
    _, actual = visual.read_png(image)
    for key in ('sha256', 'bytes', 'width', 'height'):
        if key != 'sha256' and type(record.get(key)) is not int:
            raise LocalError('Capture PNG metadata has invalid numeric types.')
        if record.get(key) != actual[key]:
            raise LocalError('Capture PNG differs from its recorded hash or dimensions.')
    expected = (390, 844) if image_id.startswith('phone-') else (1024, 768)
    if (actual['width'], actual['height']) != expected:
        raise LocalError('Capture PNG does not match the fixed desktop/phone viewport.')
    if negative and (record.get('candidate_image') is not False or record.get('kind') != 'blank-page'):
        raise LocalError('The required blank negative control is not identified separately.')
    return {'id': image_id, 'label': 'desktop-playing' if negative else image_id,
            'path': image, 'metadata': actual, 'negative_control': negative}


def _manifest(path):
    manifest_path = Path(path).resolve()
    manifest, digest = _read_json(manifest_path)
    before, after = manifest.get('workspace_sha256'), manifest.get('workspace_sha256_after')
    if (manifest.get('protocol') != 'spark-vision-capture-v1' or manifest.get('capture_status') != 'complete'
            or manifest.get('stage') not in visual.STAGES
            or not isinstance(before, str) or not HEX.fullmatch(before) or after != before
            or manifest.get('workspace_changed_during_capture') is not False
            or manifest.get('model_inference') is not False or manifest.get('errors') != []):
        raise LocalError('Capture manifest does not establish a complete, unchanged candidate capture.')
    contexts = manifest.get('contexts')
    if (not isinstance(contexts, list) or len(contexts) != 2
            or {item.get('label') for item in contexts if isinstance(item, dict)} != {'desktop', 'phone'}
            or any(not isinstance(item, dict) or item.get('errors') != []
                   or item.get('blocked_requests') != [] or item.get('request_failures') != [] for item in contexts)):
        raise LocalError('Capture manifest records missing contexts, runtime failures, or blocked network requests.')
    images = manifest.get('images')
    if (not isinstance(images, list) or len(images) != 4
            or any(not isinstance(item, dict) for item in images)
            or {item.get('id') for item in images} != set(IMAGE_IDS)):
        raise LocalError('Exactly the four expected positive screenshots are required.')
    by_id = {item['id']: item for item in images}
    root = manifest_path.parent
    records = [_image(manifest.get('negative_control'), root, 'negative-control', negative=True)]
    records += [_image(by_id[image_id], root, image_id) for image_id in IMAGE_IDS]
    if len({item['path'] for item in records}) != 5:
        raise LocalError('Positive screenshots and negative control must use separate files.')
    return manifest, digest, records


def _result(report, image, model_id, config_sha, stage):
    if not isinstance(report, dict):
        raise LocalError('Visual checker did not return a report.', 502)
    if report.get('generation_state_uncertain') is not False:
        raise LocalError('Visual generation is uncertain; no further native call is permitted.', 503)
    if (report.get('native_response_received') is not True or report.get('postflight_verified') is not True
            or type(report.get('native_post_attempts')) is not int or report['native_post_attempts'] != 1
            or report.get('model') != model_id or report.get('stage') != stage
            or report.get('label') != image['label']
            or not isinstance(report.get('config'), dict) or report['config'].get('sha256') != config_sha):
        raise LocalError('Visual report lacks matching model, completed response, or postflight evidence.', 502)
    screenshot = report.get('screenshot')
    if (not isinstance(screenshot, dict)
            or any(screenshot.get(key) != image['metadata'][key] for key in ('sha256', 'bytes', 'width', 'height'))):
        raise LocalError('Visual report reviewed a different screenshot.', 502)
    verdict = visual.parse_verdict(json.dumps(report.get('verdict'), allow_nan=False), stage)
    passed = verdict['conclusive'] and all(check['passed'] for check in verdict['checks'].values())
    expected_status = 'automated_visual_pass' if passed else 'automated_visual_fail'
    if type(report.get('passed')) is not bool or report['passed'] != passed or report.get('status') != expected_status:
        raise LocalError('Visual report contradicts its structured verdict.', 502)
    visual._usage({'usage': report.get('usage')})
    if not verdict['conclusive']:
        raise LocalError('Visual verdict is inconclusive; review stops without retry.', 502)
    return verdict


def review(model_config, capture_manifest, output_dir, relay_state=None, *,
           checker=visual.check, identity_reader=listener_identity):
    """Reserve a fresh evidence directory, then run zero to five serial reviews."""
    out = Path(output_dir).absolute()
    try:
        out.mkdir(parents=True, exist_ok=False)
    except OSError:
        raise LocalError('Batch output must be a new directory; existing evidence cannot be reused.') from None
    report = {'revision': REVISION, 'started_at': now(), 'status': 'review_in_progress', 'passed': False,
              'generation_state_uncertain': False, 'max_native_calls': 5, 'review_calls': 0,
              'reviews': [], 'failed_checks': [], 'human_review_required': False,
              'review_mode': 'automated_native', 'usage_complete': True,
              'usage': {'prompt_tokens': 0, 'completion_tokens': 0, 'total_tokens': 0},
              'scope': 'Automated screenshot checks only; original deterministic browser acceptance remains required.',
              'candidate_integrity_scope': 'Capture manifest before/after hashes; container game paths are not read on the host.'}
    aggregate = out / 'aggregate.json'
    write_json(aggregate, {**report, 'generation_state_uncertain': True}, exclusive=True)
    try:
        manifest, manifest_sha, images = _manifest(capture_manifest)
        raw_model, config_sha = _read_json(model_config)
        model = validate_model(raw_model)
        if model.get('transport', 'local') != 'local':
            raise LocalError('Batch vision review requires the direct host loopback model configuration.')
        report.update(stage=manifest['stage'], workspace_sha256=manifest['workspace_sha256'], model=model['api_model'],
                      capture_manifest={'path': str(Path(capture_manifest).absolute()), 'sha256': manifest_sha},
                      model_config={'path': str(Path(model_config).absolute()), 'sha256': config_sha},
                      visual_profile=model.get('visual_profile', {'revision': 'dflash-required-v1'}))
        pinned = _guard(model, relay_state, identity_reader)
        report['native_guard'] = pinned
        for image in images:
            if _read_json(model_config)[1] != config_sha or _read_json(capture_manifest)[1] != manifest_sha:
                raise LocalError('Model configuration or capture manifest changed during review.', 503)
            _, actual = visual.read_png(image['path'])
            if actual != image['metadata']:
                raise LocalError('Screenshot changed after preflight validation.')
            _guard(model, relay_state, identity_reader, pinned)
            evidence_path = out / (image['id'] + '.json')
            write_json(evidence_path, {'revision': REVISION, 'status': 'review_not_completed',
                                      'generation_state_uncertain': True, 'image_id': image['id']}, exclusive=True)
            report['review_calls'] += 1
            report['generation_state_uncertain'] = True
            write_json(aggregate, report)
            try:
                result = checker(Path(model_config), image['path'], manifest['stage'], label=image['label'])
            except Exception:
                report['usage_complete'] = False
                raise LocalError('Visual checker raised before settling its reserved call; no retry is permitted.', 503) from None
            write_json(evidence_path, result)
            entry = {'image_id': image['id'], 'report': evidence_path.name, 'negative_control': image['negative_control'],
                     'screenshot_sha256': image['metadata']['sha256']}
            report['reviews'].append(entry)
            report['generation_state_uncertain'] = not isinstance(result, dict) or result.get('generation_state_uncertain') is not False
            try:
                usage = visual._usage({'usage': result.get('usage')}) if isinstance(result, dict) else None
                if usage is None:
                    raise LocalError('Missing usage')
                for key in report['usage']:
                    report['usage'][key] += usage[key]
            except LocalError:
                report['usage_complete'] = False
            _guard(model, relay_state, identity_reader, pinned)
            verdict = _result(result, image, model['api_model'], config_sha, manifest['stage'])
            if visual.read_png(image['path'])[1] != image['metadata']:
                raise LocalError('Screenshot changed while it was being reviewed.')
            failures = [{'image_id': image['id'], 'check': key, 'evidence': value['evidence']}
                        for key, value in verdict['checks'].items() if not value['passed']]
            if image['negative_control']:
                if verdict['checks']['nonblank_scene']['passed'] is not False:
                    raise LocalError('Negative control was not conclusively recognized as blank; positive review is blocked.')
                report['negative_control_passed'] = True
                entry['calibration_passed'] = True
            else:
                report['failed_checks'].extend(failures)
                entry['passed'] = result['passed']
            write_json(aggregate, report)
        if _read_json(model_config)[1] != config_sha or _read_json(capture_manifest)[1] != manifest_sha:
            raise LocalError('Model configuration or capture manifest changed before review completion.', 503)
        for image in images:
            if visual.read_png(image['path'])[1] != image['metadata']:
                raise LocalError('Screenshot changed before review completion.')
        report['passed'] = report.get('negative_control_passed') is True and not report['failed_checks'] and len(report['reviews']) == 5
        if not report['passed']:
            report['error'] = 'One or more candidate screenshots failed conclusive visual checks.'
    except LocalError as exc:
        report['error'] = str(exc)
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        report['error'] = 'Batch input or review evidence is invalid; no further call was submitted.'
    finally:
        report['status'] = 'automated_visual_pass' if report['passed'] else 'automated_visual_fail'
        report['finished_at'] = now()
        write_json(aggregate, report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model-config', required=True, type=Path)
    parser.add_argument('--capture-manifest', required=True, type=Path)
    parser.add_argument('--output-dir', required=True, type=Path)
    parser.add_argument('--relay-state', type=Path)
    args = parser.parse_args(argv)
    try:
        result = review(args.model_config, args.capture_manifest, args.output_dir, args.relay_state)
    except LocalError as exc:
        print(str(exc))
        return 2
    print(json.dumps({'status': result['status'], 'output': str(args.output_dir / 'aggregate.json'),
                      'review_calls': result['review_calls'], 'generation_state_uncertain': result['generation_state_uncertain']}))
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
