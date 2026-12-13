from __future__ import annotations
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import queue
import subprocess
import threading
import time
from typing import Any, cast
import urllib.parse
from .common import CompletedRejection, LocalError, append_json, now, offline_env, request_json
from llmstack.managed_config import unchanged
from llmstack.native_metrics import response_evidence
from llmstack.generation_policy import reasoning_policy, sampler_defaults, validate_sampling, SAMPLERS
from .protocol import (anthropic_to_openai, openai_to_anthropic, sse_events,
                       ToolContractError, tool_selection_evidence, message_shape,
                       NativeCapabilityError, EmptyCompletionError, validate_native_message_layout)


class Engine:
    """One backend, one request, exact token counting, no transparent retry."""
    def __init__(self, cfg, alias, token, *, requester=request_json, counter=None):
        self.cfg, self.alias, self.token = cfg, alias, token
        self.model = cfg['models'][alias]
        self.reasoning = reasoning_policy(self.model, output_tokens=cfg['output_tokens'])
        self.base = f"http://127.0.0.1:{cfg['backend_port']}"
        self.lock = threading.Lock()
        self.counter_override = counter
        self.last_count_details = {}
        self.requester = requester
        self.omlx = None
        self.omlx_settings_fingerprint = cfg.get('_omlx_settings_fingerprint')
        if self.model['type'] == 'omlx':
            from llmstack.omlx import OMLXClient
            self.omlx = cfg.get('_host_relay_client') if self.model.get('transport') == 'host-relay-v1' else None
            if self.omlx is None:
                self.omlx = OMLXClient(self.model, requester=None if requester is request_json else requester)
        self.poisoned = False
        self.tool_gate_passed = False
        self.direct_text_gate_passed = False
        self.tool_contract_blocked = False
        self.session_id = cfg.get('_session_id', '')
        self.log = Path(cfg['state_dir']) / 'gateway-events.jsonl'
        self.telemetry = cfg.get('_telemetry')
        self.probing = False
        self.probe_owner = None
        self.in_flight = False
        self.phase = 'listening'
        self.activity: dict[str, Any] | None = None
        self.stop_callback = None
        self.headroom_route = None
        self.control_lock = threading.Lock()

    def update(self, **values):
        if 'phase' in values:
            self.phase = values['phase']
        if self.telemetry:
            self.telemetry.update(**values)

    def emit(self, event, **values):
        if self.telemetry:
            self.telemetry.event(event, **values)
        else:
            append_json(self.log, {'at': now(), 'session_id': self.session_id, 'model': self.alias, 'event': event, **values})

    def assert_current(self):
        if not unchanged(self.cfg):
            self.poisoned = True
            self.tool_gate_passed = False
            self.update(phase='configuration_changed', generation_state_uncertain=True, tool_gate_passed=False,
                        last_error='llmstack_config.json changed. Stop/restart; live model or limits were not silently changed.')
            raise LocalError('Configuration changed after startup. Restart Kowalski before submitting another request.', 409)

    def worker_failed(self, reason):
        self.poisoned = True
        self.tool_gate_passed = False
        self.update(phase='failed', generation_state_uncertain=True, tool_gate_passed=False, last_error=reason)
        self.emit('worker_failed', error=reason)


    def status(self):
        from llmstack.managed_state import runtime_configuration
        current = unchanged(self.cfg)
        result = self.telemetry.snapshot() if self.telemetry else {}
        result.update(runtime_configuration(self.cfg))
        result.update(session_id=self.session_id, model=self.alias, api_model=self.model['api_model'],
                      backend=self.model['type'], backend_ownership=self.model.get('ownership', 'owned'),
                      config_path=self.cfg.get('_path'), config_sha256=self.cfg.get('_config_sha256'),
                      configuration_current=current, generation_state_uncertain=self.poisoned,
                      direct_text_gate_passed=self.direct_text_gate_passed and not self.poisoned,
                      execution_mode=('mixed' if self.cfg.get('workflow',{}).get('restored') else ('direct' if self.cfg.get('direct',{}).get('enabled') else 'claude')),
                      tool_gate_passed=self.tool_gate_passed, tool_contract_blocked=self.tool_contract_blocked, in_flight=self.in_flight,
                      phase=self.phase if current else 'configuration_changed', activity=self.activity,
                      context_tokens=self.cfg['context_tokens'], output_tokens=self.cfg['output_tokens'],
                      reasoning_policy=self.reasoning, configured_sampling=sampler_defaults(self.model),
                      transport='buffered OpenAI completion to Anthropic SSE; not token-streaming performance')
        return result

    def count(self, payload):
        validate_native_message_layout(payload, backend=self.model['type'])
        self.last_count_details = {}
        if self.counter_override:
            return self.counter_override(payload)
        if self.omlx is not None:
            self.assert_external_backend()
            item = self.omlx.check_model()
            advertised = item.get('max_model_len')
            if type(advertised) is int and advertised < self.cfg['context_tokens']:
                raise LocalError('Configured context exceeds the oMLX model catalogue limit.', 400)
            try:
                report = self.omlx.count_tokens(payload)
            except LocalError as exc:
                if exc.status >= 500:
                    # Native tokenize may load weights. A transport/server
                    # failure does not establish that this operation ended.
                    self.worker_failed('oMLX tokenization ended with uncertain native state. No retry; inspect and restart deliberately.')
                raise
            if self.cfg['context_tokens'] > report['max_model_len']:
                raise LocalError('Configured context exceeds the effective oMLX context limit. '
                                 'Review the server settings and common configuration.', 400)
            count = report['input_tokens']
            self.last_count_details = {k: v for k, v in report.items() if k != 'input_tokens'}
        elif self.model['type'] in ('mlx_packed','mlx','turboquant','dflash'):
            cmd = [self.model['runtime_python'], '-I', str(Path(__file__).with_name('token_count.py'))]
            data = {'model_path': self.model.get('tokenizer_path') or self.model['target'], 'messages': payload['messages'],
                    'tools': payload.get('tools'), 'chat_template_kwargs': payload.get('chat_template_kwargs')}
            try:
                p = subprocess.run(cmd, input=json.dumps(data), text=True, capture_output=True,
                                   timeout=45, env=offline_env())
                if p.returncode:
                    try:
                        diagnostic = json.loads(p.stdout.strip().splitlines()[-1])
                    except (ValueError, TypeError, IndexError):
                        diagnostic = {}
                    error = diagnostic.get('error') if isinstance(diagnostic, dict) else None
                    if isinstance(error, dict) and error.get('kind') == 'chat_template_error':
                        if error.get('code') == 'system_position':
                            raise NativeCapabilityError(
                                'Unexpected role "system". System message must be at the beginning. '
                                'This backend does not support mid-conversation system messages. '
                                'No inference was submitted.', 'mid_conversation_system')
                        raise NativeCapabilityError(
                            'Chat template cannot render this message structure. '
                            'No inference was submitted; repeating the same request cannot repair the template.',
                            'chat_template')
                    # Do not interpolate a full traceback or arbitrary exception text.
                    raise LocalError('Tokenizer-only runtime failed; no inference submitted. '
                                     'Run the local tokenizer diagnostic and inspect its environment.', 503)
                report = json.loads(p.stdout.strip().splitlines()[-1])
                count = report['input_tokens']
                self.last_count_details = {k: report.get(k) for k in (
                    'method', 'counter_revision', 'result_type', 'transformers_version', 'token_ids_sha256')
                    if isinstance(report.get(k), str) and len(report[k]) <= 256}
            except (subprocess.TimeoutExpired, OSError, ValueError, KeyError, IndexError, TypeError) as e:
                raise LocalError('Tokenizer-only check failed; no inference submitted.', 503) from e
        else:
            try:
                info = self.requester(self.base + '/v1/chat/completions/input_tokens', payload, timeout=30)
                count = info['input_tokens']
            except LocalError as e:
                if e.status not in (404, 405):
                    raise
                # Older llama.cpp builds expose exact template+tokenizer routes instead.
                rendered = self.requester(self.base + '/apply-template', payload, timeout=30)
                prompt = rendered.get('prompt')
                if not isinstance(prompt, str):
                    raise LocalError('llama.cpp needs input_tokens or apply-template/tokenize support.', 503)
                for tool in payload.get('tools', []):
                    if tool['function']['name'] not in prompt:
                        raise LocalError('Template token counter omitted tools. Stop rather than underestimate context.', 503)
                tokens = self.requester(self.base + '/tokenize',
                                        {'content': prompt, 'add_special': True, 'parse_special': True}, timeout=30)
                count = len(tokens['tokens'])
            except (KeyError, TypeError) as e:
                raise LocalError('Invalid llama.cpp token-count response.', 503) from e
        if type(count) is not int or count < 1:
            raise LocalError('Invalid token count.', 503)
        return count

    def assert_external_backend(self):
        if self.omlx is not None:
            if self.model.get('transport') == 'host-relay-v1':
                try:
                    from llmstack.omlx_relay import OMLXRelayClient
                    evidence = cast(OMLXRelayClient, self.omlx).attestation()
                except LocalError as exc:
                    if exc.status >= 500:
                        self.worker_failed('Host relay observation/identity failed; stop and inspect before restarting.')
                    raise
                if self.telemetry:
                    from llmstack.omlx_relay import observation_fields
                    self.telemetry.update(**observation_fields(evidence))
                settings = evidence['settings']
            else:
                self.omlx.check_server_tools()
                settings = self.omlx.check_server_settings()
            fingerprint = settings['settings_fingerprint_sha256']
            if self.omlx_settings_fingerprint is None:
                self.omlx_settings_fingerprint = fingerprint
            elif fingerprint != self.omlx_settings_fingerprint:
                self.worker_failed('oMLX settings changed during the session. Review and restart deliberately.')
                raise LocalError('oMLX settings changed during the session. Review and restart deliberately.', 409)
        identity = self.cfg.get('_external_backend_identity')
        if self.omlx is not None and identity is not None:
            from llmstack.omlx_runtime import assert_listener
            assert_listener(self.model, identity)

    def normalize(self, payload):
        if payload.get('model') != self.alias:
            raise LocalError(f'Only {self.alias} is allowed.', 404)
        if payload.get('stream'):
            raise LocalError('OpenAI streaming is not exposed. Anthropic SSE is buffered with pings.')
        if payload.get('n', 1) != 1:
            raise LocalError('Only one completion allowed.')
        # Refuse fields that would silently change meaning or weaken the measured template.
        allowed = {'model', 'messages', 'tools', 'tool_choice', 'max_tokens', 'stream', 'n', 'stop', *SAMPLERS}
        if set(payload) - allowed:
            raise LocalError('Unsupported OpenAI fields: ' + ', '.join(sorted(set(payload) - allowed)))
        if not isinstance(payload.get('messages'), list) or not payload['messages']:
            raise LocalError('messages must be a nonempty list.')
        for message in payload['messages']:
            if not isinstance(message, dict) or message.get('role') not in {'system', 'user', 'assistant', 'tool'}:
                raise LocalError('Unsupported chat message.')
            content = message.get('content')
            if content is not None and not isinstance(content, str):
                raise LocalError('Only text messages are accepted.')
            if 'reasoning_content' in message and (not self.reasoning['enabled']
                    or message.get('role') != 'assistant' or not isinstance(message['reasoning_content'], str)):
                raise LocalError('Only reasoning-enabled assistant history may contain string reasoning_content.')
        tools = [] if payload.get('tools') is None else payload['tools']
        if not isinstance(tools, list):
            raise LocalError('tools must be a list of function definitions.')
        if self.cfg.get('direct', {}).get('enabled') and not self.cfg.get('workflow', {}).get('restored') and tools:
            raise LocalError('Direct mode accepts no tool definitions or tool calls.', 400)
        seen = set()
        for tool in tools:
            fn = tool.get('function') if isinstance(tool, dict) else None
            if not isinstance(fn, dict) or tool.get('type') != 'function' or not isinstance(fn.get('name'), str) or not fn['name']:
                raise LocalError('Malformed advertised function definition.')
            if fn['name'] in seen:
                raise LocalError('Duplicate advertised tool name.')
            seen.add(fn['name'])
        requested = payload.get('max_tokens', self.cfg['output_tokens'])
        if type(requested) is not int or requested < 1:
            raise LocalError('max_tokens must be positive.')
        result: dict[str, Any] = dict(payload, model=self.model['api_model'], stream=False,
                      max_tokens=min(requested, self.cfg['output_tokens']))
        result.pop('n', None)
        if not tools:
            result.pop('tools', None)
        # Forward the complete explicit oMLX sampler; callers may override only
        # validated numeric knobs. Telemetry records exactly the submitted values.
        defaults = sampler_defaults(self.model)
        for key in (SAMPLERS if self.omlx is not None else ('temperature', 'top_p', 'top_k')):
            result.setdefault(key, defaults[key])
        validate_sampling({key: result[key] for key in SAMPLERS if key in result})
        result['chat_template_kwargs'] = {'enable_thinking': False}
        if self.model['type'] in ('llamacpp_iq2', 'omlx'):
            result['chat_template_kwargs']['preserve_thinking'] = False
        if self.reasoning['enabled']:
            reasoning_policy(self.model, output_tokens=result['max_tokens'])
            result['chat_template_kwargs'] = dict(self.reasoning['chat_template_kwargs'])
            result['thinking_budget'] = self.reasoning['budget_tokens']
        if self.omlx is not None and result.get('tool_choice') == 'none':
            # oMLX's tokenize route uses auto choice. Removing definitions on
            # both routes preserves parity while the output gate forbids calls.
            result.pop('tools', None)
        # llama.cpp recognizes this extra param. MLX reads chat_template_kwargs too.
        return result, requested

    def route_generate(self, payload):
        if self.probing and self.probe_owner != threading.get_ident():
            raise LocalError('The startup probe owns this session.',409)
        if self.headroom_route is not None:
            return self.headroom_route.call(payload)
        return self.generate(payload)

    def generate(self, payload, *, internal_headroom=False):
        try:
            return self._generate_once(payload, internal_headroom=internal_headroom)
        except CompletedRejection as first:
            # The first native call completed but its output was unusable: empty (typically a reasoning-only reply cut
            # at the thinking budget) or a tool call the server itself rejected (oMLX invalid_tool_call). Nothing was
            # executed and the budget was settled, so the state is known: allow exactly one more native submission.
            # A second such reply is fatal, as before.
            self.emit('empty_completion_retry' if isinstance(first, EmptyCompletionError) else 'completed_rejection_retry',
                      error=str(first), automatic_retries=1,
                      scope='One resubmission after a completed unusable native response; counted in the native budget.')
            try:
                response = self._generate_once(payload, internal_headroom=internal_headroom)
                self.update(last_error=None)
                return response
            except CompletedRejection:
                self.poisoned = True
                self.tool_gate_passed = False
                self.update(generation_state_uncertain=True, tool_gate_passed=False, phase='failed')
                raise

    def _generate_once(self, payload, *, internal_headroom=False):
        try:
            self.assert_current()
            if self.probing and self.probe_owner != threading.get_ident() and not internal_headroom:
                raise LocalError('Startup/tool probe owns this session; wait for it to complete.', 409)
            if self.poisoned:
                raise LocalError('Previous inference has uncertain state. Restart this owned session before another call.', 503)
            if self.tool_contract_blocked and not (self.probing and (self.probe_owner == threading.get_ident() or internal_headroom)):
                raise LocalError('Tool contract is blocked after a completed response was rejected. '
                                 'No inference was submitted. Exit Claude, inspect the selected/advertised '
                                 'tool names, and run bash bin/kowalski.bash probe. '
                                 'Do not retry the same request automatically.', 422)
            if not self.lock.acquire(blocking=False):
                raise LocalError('Only one inference request may be in flight.', 429)
        except LocalError as e:
            self.emit('request_rejected', status='rejected', http_status=e.status, error=str(e), submitted=False)
            raise
        started = time.monotonic()
        submitted = False
        native_reservation = None
        evidence = {}
        budget_evidence = {}
        tool_evidence = {}
        response = None
        self.in_flight = True
        self.update(phase='probing' if self.probing else 'tokenizing', in_flight=True)
        self.emit('request_start')
        try:
            normalized, requested = self.normalize(payload)
            allowed_tools = {t['function']['name'] for t in normalized.get('tools', [])}
            try:
                count = self.count(normalized)
            except NativeCapabilityError as exc:
                self.update(last_template_error={'capability': exc.capability, 'error': str(exc),
                            'request_shape': message_shape(payload), 'submitted': False})
                raise
            budget_evidence = {'input_tokens_counted': count, 'token_margin': self.cfg['token_margin'],
                               'requested_output_tokens': requested,
                               'effective_output_tokens': normalized['max_tokens'],
                               'context_tokens': self.cfg['context_tokens'],
                               'counter': dict(self.last_count_details),
                               'submitted_sampling': {key: normalized[key] for key in SAMPLERS if key in normalized},
                               'sampling_source': 'validated request values with explicit common-model defaults',
                               'reasoning_policy': self.reasoning}
            reserve = normalized['max_tokens'] + self.cfg['token_margin']
            if count + reserve > self.cfg['context_tokens']:
                raise LocalError(f'prompt is too long. Context budget exceeded: input={count} + output={normalized["max_tokens"]} '
                                 f'+ margin={self.cfg["token_margin"]} > {self.cfg["context_tokens"]}. '
                                 'No inference, truncation, context shift, or limit increase was attempted. Clear the conversation or change the common configuration while stopped.', 400)
            self.assert_current()
            self.update(phase='probing' if self.probing else 'generating')
            backend_payload = dict(normalized)
            # MLX-LM 0.31.3 does not implement tool_choice. Preserve the requested
            # contract with post-generation validation; do not claim guided decoding.
            if self.model['type'] in ('mlx_packed','mlx','turboquant','dflash'):
                backend_payload.pop('tool_choice', None)
            if self.omlx is not None:
                self.assert_external_backend()
                if self.poisoned:
                    raise LocalError('Session stopped or became uncertain during tokenization. No generation was submitted.', 503)
                from llmstack.three_loop.native_budget import reserve
                native_reservation = reserve(self.cfg, count, normalized['max_tokens'])
                submitted = True
                response = self.omlx.chat(backend_payload, timeout=self.cfg['request_timeout_seconds'])
                self.assert_external_backend()
            else:
                from llmstack.three_loop.native_budget import reserve
                native_reservation = reserve(self.cfg, count, normalized['max_tokens'])
                submitted = True
                response = self.requester(self.base + '/v1/chat/completions', backend_payload,
                                          timeout=self.cfg['request_timeout_seconds'])
            if native_reservation is not None:
                from llmstack.three_loop.native_budget import settle
                settle(self.cfg, native_reservation, response)
                native_reservation = None
            if not isinstance(response, dict):
                raise LocalError('Backend response must be an object.', 502)
            evidence = response_evidence(response, self.model['type'])
            tool_evidence = tool_selection_evidence(response, allowed_tools)
            actual_count = evidence['metrics']['prompt_tokens']
            if type(actual_count) is int:
                budget_evidence['native_prompt_delta'] = actual_count - count
            reported = evidence['native_model']
            evidence['native_identity'] = 'unavailable' if reported is None else ('match' if reported == self.model['api_model'] else 'mismatch')
            if evidence['native_identity'] == 'mismatch':
                raise LocalError('Native response.model does not match the configured backend model. No model substitution accepted.', 502)
            if self.poisoned:
                raise LocalError('Native response arrived after the session became uncertain; restart deliberately.', 503)
            self.assert_current()
            choices = response.get('choices')
            if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
                raise LocalError('Backend returned an invalid choice list.', 502)
            msg = choices[0].get('message') or {}
            if not isinstance(msg, dict):
                raise LocalError('Backend message must be an object.', 502)
            calls = msg.get('tool_calls') or []
            if not isinstance(calls, list) or not all(isinstance(c, dict) and isinstance(c.get('function'), dict) for c in calls):
                raise LocalError('Malformed native tool call list.', 502)
            usage = response.get('usage')
            if not isinstance(usage, dict):
                raise LocalError('Backend usage must be an object.', 502)
            actual = usage.get('prompt_tokens')
            if self.omlx is not None:
                if type(actual) is not int or actual != count:
                    self.poisoned = True
                    raise LocalError('oMLX chat/tokenize prompt counts differ or usage is missing. '
                                     'Reconcile the server template/settings before another request.', 502)
                if evidence['metrics']['reasoning_present'] and not self.reasoning['enabled']:
                    self.poisoned = True
                    raise LocalError('oMLX returned reasoning although thinking was disabled. '
                                     'Review forced server template settings before another request.', 502)
            if type(actual) is int and actual > count + self.cfg['token_margin']:
                self.poisoned = True
                raise LocalError(f'Backend prompt count exceeds tokenizer estimate plus margin: '
                                 f'counted={count}, native={actual}, delta={actual-count}, '
                                 f'margin={self.cfg["token_margin"]}. Reconcile tokenization before retry.', 502)
            openai_to_anthropic(response, alias=self.alias, allowed_tools=allowed_tools,
                                reasoning_enabled=self.reasoning['enabled'])
            tool_choice = normalized.get('tool_choice', 'auto')
            if tool_choice == 'none' and calls:
                raise LocalError('Backend emitted a tool call when none was allowed.', 422)
            if tool_choice == 'required' and not calls:
                raise LocalError('Backend did not produce the required structured tool call.', 422)
            if isinstance(tool_choice, dict):
                expected = tool_choice.get('function', {}).get('name')
                if not calls or any(c.get('function', {}).get('name') != expected for c in calls):
                    raise LocalError('Backend did not produce the selected structured tool call.', 422)
            self.emit('request', status='truncated' if evidence.get('finish_reason') == 'length' else 'ok',
                      **budget_evidence, **evidence, tool_selection=tool_evidence,
                      wall_seconds=time.monotonic()-started)
            return response
        except LocalError as e:
            if native_reservation is not None:
                from llmstack.three_loop.native_budget import settle
                # A completed rejection ended the generation with a known outcome; its reserved output is charged, not left pending.
                settle(self.cfg, native_reservation, response, uncertain=response is None and not isinstance(e, CompletedRejection))
                native_reservation = None
            if isinstance(e, ToolContractError):
                # Native generation completed. Reject the whole tool response and
                # close the agent gate, without falsely declaring a dead worker.
                # A real probe is required; no auto-retry or tool-name repair.
                self.tool_contract_blocked = True
                self.tool_gate_passed = False
                self.direct_text_gate_passed = False
                self.update(direct_text_gate_passed=False)
                self.update(tool_contract_blocked=True, last_tool_error={
                    'at': now(), 'session_id': self.session_id, 'model': self.alias,
                    'error': str(e), 'http_status': e.status, **e.details})
            if submitted and e.status >= 500 and not isinstance(e, CompletedRejection):
                self.poisoned = True
            self.emit('request', status='error', http_status=e.status, error=str(e), submitted=submitted, **budget_evidence, **evidence, tool_selection=tool_evidence,
                      wall_seconds=time.monotonic()-started)
            if self.poisoned: self.tool_gate_passed = False
            self.update(last_error=str(e), generation_state_uncertain=self.poisoned, tool_gate_passed=self.tool_gate_passed)
            raise
        finally:
            self.in_flight = False
            phase = 'failed' if self.poisoned else ('probing' if self.probing else ('ready' if self.tool_gate_passed or (self.direct_text_gate_passed and (self.cfg.get('direct', {}).get('enabled') or self.cfg.get('workflow',{}).get('restored'))) else 'not_ready'))
            self.update(phase=phase, in_flight=False)
            self.lock.release()

    def convert_anthropic(self, body, *, endpoint='/v1/messages', api_model=None):
        """Validate before inference, with content-free evidence for both endpoints."""
        shape = message_shape(body)
        try:
            result = anthropic_to_openai(body, alias=self.alias,
                                          api_model=self.alias if api_model is None else api_model,
                                          reasoning_enabled=self.reasoning['enabled'],
                                          thinking_budget_tokens=self.reasoning['budget_tokens'])
            validate_native_message_layout(result, backend=self.model['type'])
        except LocalError as exc:
            self.emit('request_rejected', stage='message_conversion', status='rejected',
                      endpoint=endpoint, error=str(exc), http_status=exc.status,
                      submitted=False, request_shape=shape,
                      capability=getattr(exc, 'capability', None),
                      native_message_index=getattr(exc, 'native_index', None))
            # Input-format rejection is not evidence of a dead/uncertain worker.
            # Session, tool gate, token limits and native identity stay unchanged.
            raise
        self.update(last_request_shape=shape)
        if self.telemetry:
            snapshot = self.telemetry.snapshot()
            previous = snapshot.get('last_protocol_error') or {}
            if previous and snapshot.get('last_error') == previous.get('error'):
                self.update(last_error=None)
        return result

    def anthropic(self, body):
        payload = self.convert_anthropic(body)
        response = self.route_generate(payload)
        return openai_to_anthropic(response, alias=self.alias,
                                  allowed_tools={t['function']['name'] for t in payload.get('tools', [])},
                                  reasoning_enabled=self.reasoning['enabled'])

    def probe(self, tools=None):
        self.assert_current()
        if self.activity and self.activity.get('kind') not in ('probe','loop'):
            raise LocalError('Exit the active Claude/evaluation client before running the tool probe.', 422)
        if not self.control_lock.acquire(blocking=False):
            raise LocalError('A readiness/control operation is already running.', 409)
        self.probing = True
        self.probe_owner = threading.get_ident()
        self.tool_gate_passed = False
        self.update(phase='probing', tool_gate_passed=False)
        try:
            direct = (not tools) if tools is not None else (self.cfg.get('direct', {}).get('enabled', False) and not self.cfg.get('workflow',{}).get('restored'))
            result = self._probe_text() if direct else self._probe()
            self.tool_contract_blocked = False
            self.update(phase='ready', tool_gate_passed=self.tool_gate_passed,
                        direct_text_gate_passed=self.direct_text_gate_passed,
                        tool_contract_blocked=False, last_error=None)
            self.emit('direct_text_gate' if direct else 'tool_gate', passed=True)
            return result
        except LocalError as e:
            self.update(phase='failed' if self.poisoned else 'not_ready', tool_gate_passed=False, last_error=str(e))
            self.emit('tool_gate', passed=False, error=str(e))
            raise
        finally:
            self.probing = False
            self.probe_owner = None
            self.control_lock.release()

    def _probe_text(self):
        """Direct generation needs text readiness, not an unused synthetic tool contract."""
        self.direct_text_gate_passed = False
        response = self.route_generate({'model': self.alias, 'max_tokens': self._probe_output(64),
                                  'messages': [{'role': 'user', 'content': 'Reply with READY and nothing else.'}]})
        choice = response['choices'][0]
        if choice.get('finish_reason') != 'stop' or choice.get('message', {}).get('content', '').strip() != 'READY':
            raise LocalError('Direct text readiness failed; no task started.', 422)
        self.assert_current()
        if self.poisoned: raise LocalError('Uncertain native state; no direct admission.', 503)
        self.direct_text_gate_passed = True
        return {'passed': True, 'mode': 'direct', 'tool_gate_passed': False,
                'checks': ['complete READY text'], 'external_tools_executed': False,
                'coding_benchmark_pass': False, 'session_id': self.session_id}

    def _probe(self):
        """Synthetic data only; tests genuine API tool calls and tool-result handling."""
        self.tool_gate_passed = False
        first = {'model': self.alias, 'max_tokens': self._probe_output(64),
                 'messages': [{'role': 'user', 'content': 'Reply with READY and nothing else.'}]}
        readiness = self.anthropic(first)
        if readiness['stop_reason'] != 'end_turn' or ''.join(x.get('text','') for x in readiness['content']).strip() != 'READY':
            raise LocalError('Readiness did not return exactly READY. Inspect output; no tool gate granted.', 422)
        tool = {'name': 'lookup_order', 'description': 'Look up the specified synthetic order. This is a probe, not a real external tool.',
                'input_schema': {'type': 'object', 'properties': {'order_id': {'type': 'string'}}, 'required': ['order_id'], 'additionalProperties': False}}
        question = {'role': 'user', 'content': 'Use lookup_order for order ORD-27A9. Do not answer without calling it.'}
        # Tool-call framing may require more output than the short text probes.
        # Keep one bounded request and the same strict round-trip validation.
        req = {'model': self.alias, 'max_tokens': self._probe_output(1024), 'messages': [question], 'tools': [tool],
               'tool_choice': {'type': 'tool', 'name': 'lookup_order'}}
        answer = self.anthropic(req)
        calls = [x for x in answer['content'] if x['type'] == 'tool_use']
        if answer['stop_reason'] != 'tool_use' or len(calls) != 1 or calls[0]['input'] != {'order_id': 'ORD-27A9'}:
            raise LocalError('Tool-call contract failed. Model remains usable for plain chat, not admitted to Claude.', 422)
        history = [question, {'role': 'assistant', 'content': answer['content']},
                   {'role': 'user', 'content': [
                       {'type': 'tool_result', 'tool_use_id': calls[0]['id'], 'content': '{"status":"OK-9X4"}'},
                       {'type': 'text', 'text': 'Reply with the exact status string from the tool result, and nothing else.'}]}]
        last = self.anthropic({'model': self.alias, 'max_tokens': self._probe_output(64), 'messages': history, 'tools': [tool],
                               'tool_choice': {'type': 'none'}})
        text = ''.join(x.get('text', '') for x in last['content']).strip()
        if last['stop_reason'] != 'end_turn' or text != 'OK-9X4':
            raise LocalError('Tool-result round trip failed. No external tool was executed.', 422)
        self.assert_current()
        if self.poisoned:
            raise LocalError('Session became uncertain during the tool gate; no admission granted.', 503)
        self.tool_gate_passed = True
        self.direct_text_gate_passed = True
        result = {'at': now(), 'session_id': self.session_id, 'model': self.alias, 'passed': True,
                  'checks': ['ready', 'structured tool call', 'synthetic tool result'],
                  'external_tools_executed': False, 'coding_benchmark_pass': False}
        append_json(Path(self.cfg['state_dir']) / 'tool-gates.jsonl', result)
        return result

    def _probe_output(self, final_allowance):
        # Same reasoning policy as coding, with one bounded call per check.
        # Off-mode allowances stay unchanged; reasoning shares the output cap.
        return min(self.cfg['output_tokens'], final_allowance + self.reasoning['budget_tokens'])


class LocalServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def build_server(engine: Engine, *, private=False, port=None, token=None, route_guard=None):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, format: str, *args: Any) -> None:
            pass

        def send_json(self, value, status=200):
            data = json.dumps(value, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            if status == 422:
                self.send_header('x-should-retry', 'false')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(data)

        def auth(self):
            host = self.headers.get('Host', '').split(':', 1)[0]
            if host not in {'127.0.0.1', 'localhost'} or self.headers.get('Origin'):
                raise LocalError('Invalid Host or cross-origin browser request.', 403)
            supplied = self.headers.get('Authorization', '')
            key = supplied[7:] if supplied.startswith('Bearer ') else self.headers.get('x-api-key', '')
            if not hmac.compare_digest(key, token or engine.token):
                raise LocalError('Local gateway authentication required.', 401)

        def body(self):
            if self.headers.get('Transfer-Encoding'):
                raise LocalError('Chunked request bodies are unsupported.')
            try:
                n = int(self.headers.get('Content-Length', 0))
            except ValueError as e:
                raise LocalError('Invalid content length.') from e
            if not 0 < n <= 2 * 1024 * 1024:
                raise LocalError('Request must be between 1 byte and 2 MiB.', 413)
            self.connection.settimeout(30)
            value = json.loads(self.rfile.read(n))
            if not isinstance(value, dict):
                raise LocalError('Request body must be an object.')
            return value

        def error(self, e):
            self.close_connection = True
            self.send_json({'type': 'error', 'error': {'type': 'invalid_request_error' if e.status < 500 else 'api_error', 'message': str(e)}}, e.status)

        def do_GET(self):
            try:
                self.auth()
                path = urllib.parse.urlsplit(self.path).path
                if path == '/status':
                    self.send_json(engine.status())
                elif path == '/v1/models':
                    self.send_json({'object': 'list', 'data': [{'id': engine.alias, 'object': 'model'}]})
                else:
                    raise LocalError('Unknown endpoint.', 404)
            except LocalError as e:
                self.error(e)

        def do_POST(self):
            try:
                self.auth()
                body = self.body()
                path = urllib.parse.urlsplit(self.path).path
                if not private and engine.session_id and self.headers.get('X-Kowalski-Session') != engine.session_id:
                    raise LocalError('Session identity missing or stale. Reattach through Kowalski; no cross-session request is accepted.', 409)
                if private and path != '/v1/chat/completions':
                    raise LocalError('Private Headroom guard only accepts OpenAI chat.',404)
                if path not in ('/control/stop', '/control/activity'):
                    engine.assert_current()
                if path == '/control/stop':
                    if engine.in_flight or engine.probing or engine.activity:
                        raise LocalError('Session is busy. Finish/interrupt the client first; Ctrl+C in the owning terminal is the explicit emergency stop.', 409)
                    if not engine.stop_callback:
                        raise LocalError('This test server has no managed stop callback.', 503)
                    self.send_json({'stopping': True, 'session_id': engine.session_id})
                    threading.Thread(target=engine.stop_callback, daemon=True).start()
                elif path == '/control/activity':
                    state = body.get('state')
                    if state not in ('started', 'finished', 'failed') or body.get('kind') not in ('claude', 'reasoning', 'speed', 'agent-pack', 'probe', 'chat', 'direct', 'loop'):
                        raise LocalError('Invalid activity record.')
                    if not isinstance(body.get('id'), str) or not 1 <= len(body['id']) <= 64:
                        raise LocalError('Invalid activity identity.')
                    with engine.control_lock:
                        if state == 'started':
                            engine.assert_current()
                            if engine.activity or engine.probing or engine.in_flight:
                                raise LocalError('Another operation is running in this session.', 409)
                            engine.activity = {k:body[k] for k in ('id','kind')}
                            if 'pid' in body:
                                from llmstack.workflows.resources import checked_process
                                pid,born=checked_process(body.get('pid'),body.get('create_time'))
                                engine.activity.update(pid=pid,create_time=born)
                            engine.activity['started_at'] = now()
                        else:
                            if not engine.activity or engine.activity['id'] != body['id']:
                                raise LocalError('Activity no longer belongs to this operation.', 409)
                            engine.activity = None
                        engine.update(activity=engine.activity)
                        engine.emit('activity', state=state, activity_id=body['id'], kind=body['kind'])
                    self.send_json({'recorded': True, 'session_id': engine.session_id})
                elif path == '/control/evaluation':
                    allowed = {'suite','run_id','stage','task','completed','passed','failed','planned','not_run','result_path','executor','previous_executor','outcome','attempt',
                               'phase','milestone','memory_store','stop_reason','native_calls','input_tokens','output_tokens'}
                    if set(body)-allowed or body.get('suite') not in ('reasoning','speed','agent-pack','direct','loop'):
                        raise LocalError('Invalid evaluation progress.')
                    if not engine.activity or engine.activity.get('kind') != body['suite']:
                        raise LocalError('Evaluation progress must belong to the active suite operation.', 409)
                    if not isinstance(body.get('run_id'), str) or not body['run_id'] or len(body['run_id']) > 200:
                        raise LocalError('Invalid evaluation run identity.')
                    if body.get('stage') not in ('started', 'running', 'completed', 'failed'):
                        raise LocalError('Invalid evaluation stage.')
                    numeric = {'completed', 'passed', 'failed', 'planned', 'not_run','attempt',
                               'native_calls','input_tokens','output_tokens'}
                    for k, value in body.items():
                        if k in numeric:
                            if type(value) is not int or value < 0:
                                raise LocalError('Evaluation counts must be nonnegative integers.')
                        elif value is not None and (not isinstance(value, str) or len(value) > 1024):
                            raise LocalError('Invalid evaluation progress field.')
                    prior = engine.telemetry.snapshot().get('evaluation') if engine.telemetry else None
                    previous = prior if isinstance(prior, dict) else {}
                    same = previous.get('run_id') == body['run_id']
                    if same and previous.get('suite') != body['suite']:
                        raise LocalError('Evaluation run identity belongs to another suite.', 409)
                    merged = {**previous, **body} if same else dict(body)
                    complete, passed, failed, planned = (merged.get(k) for k in ('completed','passed','failed','planned'))
                    if complete is not None and planned is not None and complete > planned:
                        raise LocalError('Completed evaluation count exceeds planned count.')
                    if complete is not None and ((passed or 0) + (failed or 0)) > complete:
                        raise LocalError('Evaluation pass/fail counts exceed attempted tasks.')
                    if complete is not None and planned is not None and merged.get('not_run') is not None:
                        if complete + merged['not_run'] > planned:
                            raise LocalError('Evaluation not-run count is inconsistent.')
                    if same and complete is not None and complete < previous.get('completed', 0):
                        raise LocalError('Evaluation progress cannot move backwards within the same run.')
                    if same and any(merged.get(key, 0) < previous.get(key, 0)
                                    for key in ('native_calls', 'input_tokens', 'output_tokens')):
                        raise LocalError('Evaluation native usage cannot move backwards within the same run.')
                    engine.update(evaluation=merged)
                    engine.emit('evaluation', **body)
                    self.send_json({'recorded': True, 'session_id': engine.session_id})
                elif path == '/probe':
                    self.send_json(engine.probe(tools=body.get('tools')))
                elif path == '/v1/messages/count_tokens':
                    payload = engine.convert_anthropic(body, endpoint='/v1/messages/count_tokens',
                        api_model=engine.alias if engine.omlx is not None else engine.model['api_model'])
                    if engine.omlx is not None:
                        payload, _ = engine.normalize(payload)
                    if engine.poisoned:
                        raise LocalError('Uncertain generation state; restart the session.', 503)
                    if not engine.lock.acquire(blocking=False):
                        raise LocalError('Only one inference/tokenization operation at a time.', 429)
                    previous_phase = engine.phase
                    try:
                        if engine.omlx is not None:
                            engine.in_flight = True
                            engine.update(in_flight=True, phase='tokenizing')
                        self.send_json({'input_tokens': engine.count(payload)})
                    finally:
                        if engine.omlx is not None:
                            engine.in_flight = False
                            engine.update(in_flight=False, phase='failed' if engine.poisoned else previous_phase)
                        engine.lock.release()
                elif path == '/v1/chat/completions':
                    self.send_json((route_guard.handle_private(body) if route_guard is not None else engine.generate(body,internal_headroom=True)) if private else engine.route_generate(body))
                elif path == '/v1/messages':
                    if body.get('stream'):
                        # Validate the schema before committing an HTTP 200 stream.
                        engine.convert_anthropic(body)
                        self.stream_message(body)
                    else:
                        self.send_json(engine.anthropic(body))
                else:
                    raise LocalError('Unknown endpoint.', 404)
            except LocalError as e:
                self.error(e)
            except (ValueError, KeyError, TypeError) as e:
                self.error(LocalError('Malformed request: ' + str(e)))
            except (BrokenPipeError, ConnectionResetError):
                pass

        def event(self, kind, value):
            self.wfile.write(('event: ' + kind + '\ndata: ' + json.dumps(value, ensure_ascii=False) + '\n\n').encode())
            self.wfile.flush()

        def stream_message(self, body):
            # No chunk is claimed to be a generated token before backend completion.
            q = queue.Queue(maxsize=1)
            def work():
                try:
                    q.put((True, engine.anthropic(body)))
                except LocalError as e:
                    q.put((False, {'type': 'invalid_request_error' if e.status < 500 else 'api_error',
                                   'message': str(e)}))
                except Exception as e:
                    q.put((False, {'type': 'api_error', 'message': str(e)}))
            threading.Thread(target=work, daemon=True).start()
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Cache-Control', 'no-cache')
            self.send_header('Connection', 'close')
            self.end_headers()
            self.close_connection = True
            try:
                self.event('ping', {'type': 'ping'})
                while True:
                    try:
                        ok, result = q.get(timeout=10)
                        break
                    except queue.Empty:
                        self.event('ping', {'type': 'ping'})
                if not ok:
                    self.event('error', {'type': 'error', 'error': result})
                    return
                for kind, value in sse_events(result):
                    self.event(kind, value)
            except (BrokenPipeError, ConnectionResetError):
                # The backend might still be computing. Do not free its request lock.
                engine.worker_failed('Streaming client disconnected; native generation state is uncertain. Restart deliberately.')
    return LocalServer(('127.0.0.1', (port or engine.cfg['gateway_port'])), Handler)
