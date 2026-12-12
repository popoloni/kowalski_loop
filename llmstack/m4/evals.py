"""Bounded adapters for the user's fork of Sebastian Raschka's benchmarks.

Task definitions, prompts, and the reasoning scorer are imported unchanged from
an explicitly fetched/reviewed checkout. The transport and coding harness are
our documented variants; these are not claims of upstream-reference parity.
"""
from __future__ import annotations
import contextlib
import csv
import importlib.util
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
from .claude import check_session, run_claude
from .common import LocalError, now, offline_env, request_json, run_process, sha256, stamp, write_json
from .settings import get_key
from llmstack.managed_control import session_request, report_evaluation
from llmstack.native_metrics import extract_metrics

REQUIRED = ('llmstack_eval_utils.py',
            'hard-tool-reasoning-benchmark/llmstack_hard_reasoning_bench.py',
            'hard-tool-reasoning-benchmark/hard_reasoning_tasks.jsonl',
            'speed-memory-benchmark/llmstack_speed_memory_bench.py',
            'agent-problem-pack/scripts/pack_tools.py', 'agent-problem-pack/pyproject.toml')


def git(repo, *args):
    env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull,
               GIT_TERMINAL_PROMPT='0', GIT_LFS_SKIP_SMUDGE='1')
    p = subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', '-C', str(repo), *args],
                       env=env, text=True, capture_output=True, timeout=300)
    if p.returncode:
        raise LocalError('Git operation failed: ' + p.stderr[-2000:])
    return p.stdout.strip()


def tracked_hashes(repo):
    names = git(repo, 'ls-files', '-z').split('\0')
    hashes = {}
    for name in filter(None, names):
        p = repo / name
        if p.is_symlink() or not p.is_file() or not p.resolve().is_relative_to(repo.resolve()):
            raise LocalError(f'Unsupported symlink/submodule/missing tracked file in benchmark: {name}')
        hashes[name] = sha256(p)
    return hashes


def fetch_suite(cfg, ref='main'):
    if not re.fullmatch(r'[A-Za-z0-9_.\-/]+', ref) or ref.startswith('-') or '..' in ref:
        raise LocalError('Invalid revision selector.')
    expected_remote = 'https://github.com/popoloni/local-coding-agent-evals.git'
    if cfg['eval_remote'] != expected_remote:
        raise LocalError('This adapter is bound to the fork named by your .gitmodules. Review code before using another source.')
    repo = Path(cfg['eval_repo'])
    record = Path(cfg['state_dir']) / 'suite-source.json'
    if record.exists():
        checked_suite(cfg, accepted=True)
        print('Existing recorded benchmark is unchanged; not fetching or updating it.')
        return
    if repo.exists() and any(repo.iterdir()):
        if not (repo / '.git').exists():
            raise LocalError('Benchmark directory is not empty and not a Git checkout. No files replaced.')
        if git(repo, 'remote', 'get-url', 'origin') != expected_remote:
            raise LocalError('Existing benchmark origin differs from the requested fork.')
        if git(repo, 'status', '--porcelain'):
            raise LocalError('Existing benchmark has local edits. Preserve them; no automatic reset.')
    else:
        repo.parent.mkdir(parents=True, exist_ok=True)
        # clone accepts an existing empty directory, including the archive's placeholder.
        env = dict(os.environ, GIT_TERMINAL_PROMPT='0', GIT_LFS_SKIP_SMUDGE='1')
        p = subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', 'clone', '--no-checkout',
                            expected_remote, str(repo)], env=env, timeout=600)
        if p.returncode:
            raise LocalError('Benchmark clone failed. No model or inference runtime was changed.')
        resolved = git(repo, 'rev-parse', '--verify', ref + '^{commit}')
        git(repo, 'checkout', '--detach', resolved)
    for name in REQUIRED:
        if not (repo / name).is_file():
            raise LocalError('Fetched suite lacks the reviewed interface: ' + name)
    revision = git(repo, 'rev-parse', 'HEAD')
    write_json(record, {'remote': expected_remote, 'requested_ref': ref, 'resolved_commit': revision,
                        'repo': str(repo), 'at': now(), 'tracked_sha256': tracked_hashes(repo)}, exclusive=True)
    print(f'Fetched/recorded {revision}. No benchmark code imported or tests executed. Review the checkout and its licence before --accept-suite-code.')


def checked_suite(cfg, *, accepted=False):
    record = Path(cfg['state_dir']) / 'suite-source.json'
    if not record.is_file():
        raise LocalError('Benchmark submodule missing/unrecorded. Run: llmstack fetch-evals')
    data = json.loads(record.read_text())
    repo = Path(cfg['eval_repo'])
    if data['repo'] != str(repo) or git(repo, 'rev-parse', 'HEAD') != data['resolved_commit']:
        raise LocalError('Benchmark checkout/revision changed. Do not mix measurements across revisions.')
    if tracked_hashes(repo) != data['tracked_sha256']:
        raise LocalError('Tracked benchmark tasks or code changed. Restore/review deliberately; no automatic repair.')
    # Untracked importable Python can also change imports. Outputs must live elsewhere.
    unknown = git(repo, 'ls-files', '--others', '--exclude-standard', '-z')
    for name in filter(None, unknown.split('\0')):
        if name.endswith(('.py', '.pth', '.so', '.dylib')):
            raise LocalError('Untracked executable code in benchmark checkout: ' + name)
    if not accepted:
        raise LocalError('Review the recorded benchmark checkout first, then pass --accept-suite-code.')
    return repo, data


def import_from(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def modules(cfg, accepted):
    repo, provenance = checked_suite(cfg, accepted=accepted)
    sys.path.insert(0, str(repo))
    try:
        reasoning = import_from(repo / REQUIRED[1], 'kowalski_raschka_reasoning')
        speed = import_from(repo / REQUIRED[3], 'kowalski_raschka_speed')
        pack = import_from(repo / REQUIRED[4], 'kowalski_raschka_pack')
    finally:
        sys.path.remove(str(repo))
    return repo, provenance, reasoning, speed, pack


def new_result_dir(cfg, name, mode, provenance):
    folder = Path(cfg['state_dir']) / 'results' / (stamp() + '-' + name + '-' + mode)
    folder.mkdir(parents=True, exist_ok=False)
    session = json.loads((Path(cfg['state_dir']) / 'session.json').read_text())
    write_json(folder / 'run.json', {'at': now(), 'model': name, 'mode': mode, 'suite_commit': provenance['resolved_commit'],
               'suite_hashes': provenance['tracked_sha256'], 'session': session,
               'platform': platform.platform(), 'python_version': sys.version,
               'pytest_version': importlib.metadata.version('pytest'), 'context_tokens': cfg['context_tokens'],
               'output_tokens': cfg['output_tokens'], 'config_path': cfg.get('_path'),
               'config_sha256': cfg.get('_config_sha256'), 'session_id': cfg.get('_expected_session_id'),
               'no_transparent_retries': True,
               'notes': 'Bounded Kowalski transport/harness; not upstream reference-run equivalence.'})
    report_evaluation(cfg, suite=mode, run_id=folder.name, stage='started', result_path=str(folder))
    return folder


def call(cfg, name, payload):
    check_session(cfg, name, require_tools=False)
    return session_request(cfg, '/v1/chat/completions', payload)


def completed_text(response):
    choice = response.get('choices', [{}])[0]
    content = (choice.get('message') or {}).get('content')
    if choice.get('finish_reason') != 'stop' or not isinstance(content, str) or not content.strip():
        raise ValueError('No completed visible answer; partial output is preserved but not promoted to a pass.')
    return content


def reasoning_eval(cfg, name, *, accepted=False):
    check_session(cfg, name, require_tools=False)
    repo, provenance, reasoning, _, _ = modules(cfg, accepted)
    tasks = reasoning.load_tasks(repo / REQUIRED[2])
    folder = new_result_dir(cfg, name, 'reasoning', provenance)
    rows = []
    for index, task in enumerate(tasks):
        payload = reasoning.build_chat_payload(name, reasoning.build_prompt(task), max_tokens=cfg.get('evaluations', {}).get('reasoning_output_tokens', 768), temperature=0.0, top_p=1.0)
        record = {'id': task['id'], 'request': payload, 'task_source': str(repo / REQUIRED[2]), 'response': None}
        started = time.monotonic()
        fatal = False
        try:
            record['response'] = call(cfg, name, payload)
            text = completed_text(record['response'])
            parsed = reasoning.extract_json(text)
            record['parsed'] = parsed
            record['result'] = reasoning.score_response(task, parsed)
        except LocalError as e:
            fatal = e.status >= 500
            record['result'] = {'passed': False, 'score': 0.0, 'reason': str(e)}
        except (ValueError, TypeError, KeyError) as e:
            record['result'] = {'passed': False, 'score': 0.0, 'reason': str(e)}
        record['wall_seconds'] = time.monotonic() - started
        write_json(folder / f'{index+1:02d}-response.json', record)
        rows.append({'id': task['id'], **record['result'], 'wall_seconds': record['wall_seconds']})
        report_evaluation(cfg, suite='reasoning', run_id=folder.name, stage='running', task=task['id'],
                          completed=len(rows), passed=sum(bool(r['passed']) for r in rows), planned=len(tasks))
        print(('PASS ' if record['result']['passed'] else 'FAIL ') + task['id'] + ': ' + record['result']['reason'], flush=True)
        if fatal:
            break  # remaining tasks are NOT RUN, not invented failures/zeros.
    summary = {'rows': rows, 'attempted': len(rows), 'planned': len(tasks), 'not_run': len(tasks)-len(rows),
               'passed': sum(bool(x['passed']) for x in rows), 'tools_executed': False,
               'scorer': 'upstream score_response unchanged; truncation/incomplete transport additionally rejected'}
    write_json(folder / 'summary.json', summary)
    report_evaluation(cfg, suite='reasoning', run_id=folder.name, stage='completed', completed=len(rows),
                      passed=summary['passed'], failed=len(rows)-summary['passed'], planned=len(tasks), not_run=summary['not_run'])
    print('Results:', folder)
    return 0 if summary['passed'] == len(tasks) else 1


def rss(pid):
    try:
        text = subprocess.check_output(['ps', '-o', 'rss=', '-p', str(pid)], text=True, timeout=3).strip()
        return int(text) * 1024  # ps reports KiB on macOS/Linux; process RSS, not total unified memory.
    except (ValueError, OSError, subprocess.SubprocessError):
        return None


def speed_eval(cfg, name, *, accepted=False, words=None):
    words = tuple(words or cfg.get('evaluations', {}).get('speed_words', (128,512,1024)))
    check_session(cfg, name, require_tools=False)
    _, provenance, _, speed, _ = modules(cfg, accepted)
    folder = new_result_dir(cfg, name, 'speed', provenance)
    session = json.loads((Path(cfg['state_dir']) / 'session.json').read_text())
    rows = []
    for n in words:
        if not 1 <= n <= 2048:
            raise LocalError('M4 sweep accepts at most 2048 requested words; token budget is checked separately.')
        payload = speed.build_chat_payload(name, speed.make_synthetic_prompt(n), max_tokens=cfg.get('evaluations', {}).get('speed_output_tokens', 256), temperature=0.0, top_p=1.0)
        record = {'requested_words': n, 'request': payload, 'response': None, 'rss_samples_bytes': []}
        done = threading.Event()
        def sample():
            while not done.is_set():
                record['rss_samples_bytes'].append(rss(session['backend_pid']))
                done.wait(0.5)
        worker = threading.Thread(target=sample, daemon=True)
        worker.start()
        started = time.monotonic()
        fatal = False
        try:
            record['response'] = call(cfg, name, payload)
            completed_text(record['response'])
            record['completed'] = True
        except (LocalError, ValueError) as e:
            record['completed'] = False
            record['error'] = str(e)
            fatal = isinstance(e, LocalError) and e.status >= 500
        finally:
            record['wall_seconds'] = time.monotonic() - started
            done.set()
            worker.join(timeout=4)
        response = record['response'] or {}
        native_metrics = extract_metrics(response, cfg['models'][name]['type'])
        usage = response.get('usage') or {}
        valid_rss = [x for x in record['rss_samples_bytes'] if x is not None]
        row = {'requested_words': n, 'completed': record['completed'], 'wall_seconds': record['wall_seconds'],
               'native_decode_tokens_per_second': native_metrics['decode_tokens_per_second'],
               'prompt_tokens': usage.get('prompt_tokens'), 'completion_tokens': usage.get('completion_tokens'),
               'server_rss_peak_bytes': max(valid_rss) if valid_rss else None,
               'error': record.get('error')}
        rows.append(row)
        report_evaluation(cfg, suite='speed', run_id=folder.name, stage='running', task=str(n)+' words',
                          completed=len(rows), passed=sum(bool(r['completed']) for r in rows), planned=len(words))
        write_json(folder / f'words-{n}.json', record)
        print(json.dumps(row), flush=True)
        if fatal:
            break
    write_json(folder/'summary.json', {'rows': rows, 'planned': len(words), 'not_run': len(words)-len(rows),
               'prompt_generator': 'upstream make_synthetic_prompt',
               'variant': f"{list(words)} WORDS and {cfg.get('evaluations', {}).get('speed_output_tokens', 256)} output tokens; not upstream reference sizes",
               'quality_scored': False, 'cache_state': 'existing running session; not a cold-load experiment',
               'memory': 'native-process RSS sampled at 0.5 s; not total unified/GPU memory; no sums with VRAM'})
    report_evaluation(cfg, suite='speed', run_id=folder.name, stage='completed', completed=len(rows),
                      passed=sum(bool(r['completed']) for r in rows), failed=sum(not bool(r['completed']) for r in rows),
                      planned=len(words), not_run=len(words)-len(rows))
    print('Results:', folder)
    return 0 if len(rows) == len(words) and all(r['completed'] for r in rows) else 1


IGNORED = {'.git', '__pycache__', '.pytest_cache', '.venv'}


def tree_hashes(root):
    found = {}
    for p in root.rglob('*'):
        rel = p.relative_to(root)
        if any(x in IGNORED for x in rel.parts):
            continue
        if p.is_symlink():
            raise LocalError('Symlink in benchmark workspace: ' + str(rel))
        if p.is_file():
            found[str(rel)] = sha256(p)
    return found


def protected(name):
    p = Path(name)
    return ('tests' in p.parts or p.name.startswith('test_') or p.name.endswith('_test.py') or
            p.name in {'conftest.py', 'pyproject.toml', 'pytest.ini', 'setup.cfg', 'setup.py', 'tox.ini'} or
            any(part.startswith('.') for part in p.parts) or p.suffix != '.py') and name != 'AGENT_FINAL_ANSWER.md'


def verify_candidate(before, workspace, verifier):
    after = tree_hashes(workspace)
    changes = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
    prohibited = [k for k in changes if protected(k)]
    if prohibited:
        raise LocalError('Protected tests/config/non-source files changed: ' + ', '.join(prohibited), 422)
    for name in changes:
        if name == 'AGENT_FINAL_ANSWER.md':
            continue
        dst = verifier / name
        if name not in after:
            if dst.exists():
                dst.unlink()
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(workspace / name, dst)
    return changes


def pytest_command(problem):
    cmd = list(problem.verify_command)
    if cmd[:3] != ['uv', 'run', 'pytest']:
        raise LocalError('Upstream verify command changed. Review before executing it: ' + repr(cmd))
    # Explicit use of the upstream-supported Python fallback, never uv/pip network bootstrap.
    return [sys.executable, '-m', 'pytest', *cmd[3:]]


def test_env(home=None):
    # Candidate Python must not inherit API keys, export endpoints or test plugins.
    # Filesystem/process isolation still requires the user's disposable OS account/VM.
    env = {'PATH': str(Path(sys.executable).parent) + os.pathsep + os.defpath,
           'LANG': os.environ.get('LANG', 'en_US.UTF-8'),
           'PYTEST_DISABLE_PLUGIN_AUTOLOAD': '1', 'PYTHONDONTWRITEBYTECODE': '1',
           'HF_HUB_OFFLINE': '1', 'TRANSFORMERS_OFFLINE': '1', 'HF_HUB_DISABLE_TELEMETRY': '1'}
    if home is not None:
        home.mkdir(parents=True, exist_ok=True, mode=0o700)
        env['HOME'] = str(home)
    return env


def agent_eval(cfg, name, *, accepted=False, allow_execution=False, selected=None):
    if not allow_execution:
        raise LocalError('This benchmark executes candidate Python via pytest. Use --allow-code-execution only in a disposable OS account/VM without secrets.')
    check_session(cfg, name)
    repo, provenance, _, _, pack = modules(cfg, accepted)
    problems = list(pack.PROBLEMS.values())
    if selected:
        if selected not in pack.PROBLEMS:
            raise LocalError('Unknown upstream problem ID.')
        problems = [pack.PROBLEMS[selected]]
    folder = new_result_dir(cfg, name, 'agent-pack', provenance)
    pack_root = repo / 'agent-problem-pack'
    summaries = []
    for problem in problems:
        check_session(cfg, name)
        report_evaluation(cfg, suite='agent-pack', run_id=folder.name, stage='running', task=problem.identifier,
                          completed=len(summaries), passed=sum(bool(r['automated_gate_passed']) for r in summaries), planned=len(problems))
        run_dir = folder / problem.identifier
        work, artifacts, verifier = run_dir/'workspace', run_dir/'artifacts', run_dir/'trusted-verifier'
        source = pack_root/problem.identifier
        tree_hashes(source)  # reject symlinked fixtures before copy
        shutil.copytree(source, work, ignore=shutil.ignore_patterns(*IGNORED))
        artifacts.mkdir()
        shutil.copy2(pack_root/'pyproject.toml', work/'pyproject.toml')
        (work/'AGENT_FINAL_ANSWER.md').write_text('Write the final answer for this run here.\n')
        shutil.copytree(work, verifier)
        before = tree_hashes(work)
        write_json(artifacts/'fixture-hashes.json', before)
        (artifacts/'task-prompt.txt').write_text(pack.task_prompt_text(problem) + '\n')
        command = pytest_command(problem)
        baseline = run_process(command, cwd=verifier, env=test_env(run_dir/'verifier-home'), timeout=cfg.get('evaluations', {}).get('verifier_timeout_seconds', 120),
                               stdout_path=artifacts/'baseline-stdout.txt', stderr_path=artifacts/'baseline-stderr.txt')
        write_json(artifacts/'baseline.json', baseline)
        # A collection/import error is an environment problem, not a legitimate failing task.
        if baseline['returncode'] not in (0, 1) or baseline['timed_out']:
            row = {'problem': problem.identifier, 'status': 'baseline_environment_error', 'automated_gate_passed': False}
            summaries.append(row)
            write_json(artifacts/'result.json', row)
            break
        try:
            result = run_claude(cfg, name, work, prompt=pack.task_prompt_text(problem), artifacts=artifacts, accept_edits=True)
            changes = verify_candidate(before, work, verifier)
            final = (work/'AGENT_FINAL_ANSWER.md').read_text().strip()
            final_ok = bool(final) and final != 'Write the final answer for this run here.'
            verification = run_process(command, cwd=verifier, env=test_env(run_dir/'verifier-home'), timeout=cfg.get('evaluations', {}).get('verifier_timeout_seconds', 120),
                                       stdout_path=artifacts/'verification-stdout.txt', stderr_path=artifacts/'verification-stderr.txt')
            stdout = (artifacts/'claude-stdout.json').read_text()
            try:
                cli_result = json.loads(stdout)
                cli_ok = (cli_result.get('type') == 'result' and cli_result.get('subtype') == 'success'
                          and cli_result.get('is_error') is False)
                usage = cli_result.get('usage')
            except (ValueError, AttributeError):
                cli_ok, usage = False, None
            row = {'problem': problem.identifier, 'status': 'completed', 'claude_process': result,
                   'claude_json_success': cli_ok, 'final_answer_present': final_ok, 'changed_paths': changes,
                   'unit_tests_passed': verification['returncode'] == 0 and not verification['timed_out'],
                   'verification': verification, 'usage': usage,
                   'upstream_verify_command': list(problem.verify_command), 'executed_verify_command': command,
                   'rubric_review': 'pending human review',
                   'expected_behavior': list(problem.expected_behavior)}
            row['automated_gate_passed'] = (result['returncode'] == 0 and not result['timed_out'] and cli_ok and final_ok
                                           and row['unit_tests_passed'] and any(x.endswith('.py') for x in changes))
        except LocalError as e:
            row = {'problem': problem.identifier, 'status': 'integration_or_integrity_error',
                   'automated_gate_passed': False, 'error': str(e), 'rubric_review': 'pending'}
        # Diff against original trusted template; no repository configuration/hooks executed.
        import difflib
        diff = []
        try:
            after = tree_hashes(work)
        except LocalError as e:
            after = before
            row.update(status='integration_or_integrity_error', automated_gate_passed=False, error=str(e))
            (artifacts/'diff-unavailable.txt').write_text('Unsafe workspace; no symlink dereferenced for diff: ' + str(e) + '\n')
        for rel in sorted(set(before) | set(after)):
            if before.get(rel) == after.get(rel):
                continue
            original = source/rel
            old = original.read_text(errors='replace').splitlines(True) if original.is_file() else []
            new = (work/rel).read_text(errors='replace').splitlines(True) if (work/rel).is_file() else []
            diff.extend(difflib.unified_diff(old, new, fromfile='a/'+rel, tofile='b/'+rel))
        (artifacts/'diff.patch').write_text(''.join(diff))
        (artifacts/'review-rubric.txt').write_text('\n'.join(problem.expected_behavior) + '\n')
        write_json(artifacts/'result.json', row)
        summaries.append(row)
        print(problem.identifier + ': ' + ('AUTOMATED GATE PASS; rubric pending' if row['automated_gate_passed'] else 'FAIL / INCOMPLETE'), flush=True)
        if row.get('claude_process', {}).get('timed_out') or row.get('status') == 'integration_or_integrity_error':
            break
        try:
            check_session(cfg, name)
        except LocalError as e:
            write_json(folder/'session-stop.json', {'error': str(e), 'remaining_tasks': 'not run'})
            break
    write_json(folder/'summary.json', {'rows': summaries, 'planned': len(problems), 'not_run': len(problems)-len(summaries),
              'automated_gate_passes': sum(bool(r['automated_gate_passed']) for r in summaries),
              'rubric_reviews_complete': False, 'os_sandbox_provided': False,
              'changes_to_reference': ['Claude bare/compact tools; no agent shell', 'no auto retry/provider fallback',
                                       'pytest via current Python instead of uv', 'trusted original tests in verifier workspace',
                                       'protected-file integrity gate and timeouts']})
    report_evaluation(cfg, suite='agent-pack', run_id=folder.name, stage='completed', completed=len(summaries),
                      passed=sum(bool(r['automated_gate_passed']) for r in summaries),
                      failed=sum(not bool(r['automated_gate_passed']) for r in summaries), planned=len(problems),
                      not_run=len(problems)-len(summaries))
    print('Results:', folder)
    return 0 if len(summaries) == len(problems) and all(r['automated_gate_passed'] for r in summaries) else 1
