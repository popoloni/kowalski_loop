"""Explicit, limited Anthropic text/tool protocol translation.

No guessed tool calls, generated-code execution, multimodal coercion or cloud fallback.
Cache-control hints do not confer persistence. Reasoning is an explicit session
policy; local thinking signatures are integrity markers, never provider signatures.
"""
from __future__ import annotations
import json
import hashlib
import re
import uuid
from .common import CompletedRejection, LocalError


class ToolContractError(LocalError):
    """A completed, rejected tool choice; not an indeterminate inference.

    No native tool call is forwarded. A managed session requires an explicit
    new probe before admitting further generations after this exception.
    """
    def __init__(self, message: str, details: dict):
        super().__init__(message, 422)
        self.details = details


class EmptyCompletionError(CompletedRejection):
    """A completed native response that carried neither text nor a tool call.

    The generation finished (finish reason and usage are recorded), nothing was
    executed and the native state is known, so this is not an uncertain inference.
    """


class NativeCapabilityError(LocalError):
    """A deterministic unsupported request feature; never a backend outage."""
    def __init__(self, message: str, capability: str, *, native_index=None):
        super().__init__(message, 400)
        self.capability = capability
        self.native_index = native_index


def validate_tool_history(messages):
    """Keep complete OpenAI tool exchanges; never guess IDs or repair results."""
    pending = set()
    seen = set()
    for message in messages:
        if not isinstance(message, dict):
            raise LocalError('Malformed tool conversation message.')
        role = message.get('role')
        if pending and role != 'tool':
            raise LocalError('Tool results must follow all pending assistant tool calls.')
        if role == 'tool':
            ident = message.get('tool_call_id')
            if not isinstance(ident, str) or ident not in pending:
                raise LocalError('Tool result has an unknown or duplicate tool_call_id.')
            if not isinstance(message.get('content'), str):
                raise LocalError('Tool result must contain text.')
            pending.remove(ident)
        calls = message.get('tool_calls')
        if calls is not None:
            if role != 'assistant' or not isinstance(calls, list) or not calls:
                raise LocalError('Only assistant messages may contain nonempty tool_calls.')
            for call in calls:
                if not isinstance(call, dict):
                    raise LocalError('Malformed historical tool call.')
                ident = call.get('id')
                fn = call.get('function')
                if (not isinstance(ident, str) or not ident or ident in seen
                        or call.get('type') != 'function' or not isinstance(fn, dict)
                        or not isinstance(fn.get('name'), str) or not fn['name']):
                    raise LocalError('Historical tool call must have a unique ID and function name.')
                try:
                    arguments = json.loads(fn['arguments'])
                except (KeyError, TypeError, ValueError):
                    raise LocalError('Historical tool arguments must be a JSON object string.') from None
                if not isinstance(arguments, dict):
                    raise LocalError('Historical tool arguments must be a JSON object string.')
                pending.add(ident)
                seen.add(ident)
    if pending:
        raise LocalError('Tool conversation ends with missing results; no messages were discarded.')


def validate_native_message_layout(payload: dict, *, backend: str) -> None:
    """Declared intersection for our two managed backends: initial system only.

    Accepting an Anthropic API role is not proof that a model Jinja template
    supports it. Do not lift later instructions into the prefix, demote them
    to user text, or patch third-party templates. The client must negotiate a
    supported request. Keep this check on count_tokens AND generation paths.
    """
    if backend not in {'mlx_packed', 'llamacpp_iq2', 'mlx', 'dflash', 'turboquant', 'omlx'}:
        raise LocalError('No message-layout contract is declared for this backend.')
    messages = payload.get('messages')
    if not isinstance(messages, list):
        raise LocalError('messages must be a list.')
    if backend == 'omlx':
        validate_tool_history(messages)
    for i, message in enumerate(messages):
        if isinstance(message, dict) and message.get('role') == 'system' and i > 0:
            # Preserve familiar upstream error wording for Claude's documented
            # mid-conversation-system capability recovery. No retry of inference
            # is requested: nothing was submitted; a changed request is required.
            raise NativeCapabilityError(
                'Unexpected role "system". System message must be at the beginning. '
                'This model does not support mid-conversation system messages. '
                'Use the top-level system parameter instead of "system" as an input message role. '
                f'Native messages[{i}] was rejected before tokenization or inference; '
                'no instructions were dropped, moved or relabelled.',
                'mid_conversation_system', native_index=i)


def diagnostic_tool_name(value) -> str:
    """Names only: no arguments, file contents, schemas or control characters.

    Names outside the ordinary tool-identifier grammar are represented by type,
    length and hash rather than interpolated into terminal/JSON diagnostics.
    Diagnostic shortening never changes the actual validation comparison.
    """
    if isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,128}', value):
        return value
    if isinstance(value, str):
        digest = hashlib.sha256(value.encode('utf-8', errors='replace')).hexdigest()[:16]
        return f'<invalid tool name: length={len(value)}, sha256={digest}>'
    return '<missing tool name>' if value is None else '<non-string tool name>'


def tool_selection_evidence(response: dict, allowed_tools: set[str]) -> dict:
    """Bounded names-only evidence, retained even when validation fails."""
    choices = response.get('choices')
    message = choices[0].get('message') if isinstance(choices, list) and len(choices) == 1 and isinstance(choices[0], dict) else None
    message = message if isinstance(message, dict) else {}
    calls = message.get('tool_calls')
    calls = calls if isinstance(calls, list) else []
    allowed = sorted(name for name in allowed_tools if isinstance(name, str))
    selected, types, unknown = [], [], []
    for call in calls[:32]:
        call = call if isinstance(call, dict) else {}
        fn = call.get('function') if isinstance(call.get('function'), dict) else {}
        name = fn.get('name')
        selected.append(diagnostic_tool_name(name))
        types.append(diagnostic_tool_name(call.get('type')))
        if not isinstance(name, str) or name not in allowed_tools:
            unknown.append(diagnostic_tool_name(name))
    return {
        'advertised_tool_names': [diagnostic_tool_name(n) for n in allowed[:64]],
        'advertised_tool_count': len(allowed),
        'selected_tool_names': selected,
        'selected_tool_types': types,
        'tool_call_count': len(calls),
        'unadvertised_tool_names': unknown,
        'diagnostic_limited': len(allowed) > 64 or len(calls) > 32,
        'tool_arguments_recorded': False,
    }


def plain_text(value) -> str:
    if value is None:
        return ''
    if isinstance(value, str):
        return value
    if isinstance(value, list) and all(isinstance(x, dict) and x.get('type') == 'text' and isinstance(x.get('text'), str) for x in value):
        return '\n'.join(x['text'] for x in value)
    raise LocalError('This bounded bridge supports text and client tool blocks only; images/documents are unsupported.')


# Current Messages API supports in-history text system messages. This bridge
# preserves them at their original position; it never promotes user/tool text.
# Reference: https://platform.claude.com/docs/en/build-with-claude/mid-conversation-system-messages
KNOWN_ROLES = frozenset({'system', 'user', 'assistant', 'tool', 'developer', 'function'})
KNOWN_BLOCKS = frozenset({'text', 'tool_use', 'tool_result', 'thinking', 'redacted_thinking',
    'image', 'document', 'tool_addition', 'tool_removal', 'tool_reference',
    'server_tool_use', 'mcp_tool_use', 'mcp_tool_result', 'search_result'})


def schema_label(value, known: frozenset[str]) -> str:
    """Only known schema enum values are echoed; never echo arbitrary content."""
    if isinstance(value, str) and value in known:
        return value
    if value is None:
        return '<missing-or-null>'
    if isinstance(value, str):
        h = hashlib.sha256(value.encode('utf-8', errors='replace')).hexdigest()[:12]
        return f'<unknown string: length={len(value)}, sha256={h}>'
    return '<' + type(value).__name__ + '>'


def message_shape(request: dict) -> dict:
    """Bounded protocol metadata. No message text, IDs, paths or tool arguments."""
    source = request.get('messages')
    source = source if isinstance(source, list) else []
    # Retain both ends of a long conversation, without unbounded telemetry.
    indices = list(range(len(source))) if len(source) <= 64 else list(range(32)) + list(range(len(source)-32, len(source)))
    items = []
    limited = len(source) > 64
    for index in indices:
        item = source[index]
        if not isinstance(item, dict):
            items.append({'index': index, 'item_type': type(item).__name__, 'role': '<not-an-object>'})
            continue
        content = item.get('content')
        blocks = []
        if isinstance(content, list):
            limited = limited or len(content) > 32
            blocks = [schema_label(b.get('type'), KNOWN_BLOCKS) if isinstance(b, dict)
                      else '<' + type(b).__name__ + '>' for b in content[:32]]
        items.append({'index': index, 'role': schema_label(item.get('role'), KNOWN_ROLES),
                      'content_type': type(content).__name__, 'block_types': blocks,
                      'has_clear_at': 'clear_at' in item,
                      'has_output_config': 'output_config' in item})
    return {'message_count': len(source), 'messages_is_list': isinstance(request.get('messages'), list),
            'message_roles': [i['role'] for i in items], 'messages': items,
            'top_level_system_present': request.get('system') is not None,
            'top_level_system_type': type(request.get('system')).__name__,
            'output_format_requested': bool(isinstance(request.get('output_config'), dict)
                                            and request['output_config'].get('format')),
            'diagnostic_limited': limited, 'message_content_recorded': False,
            'tool_arguments_recorded': False}


def system_message_text(item: dict, index: int, source: list, pending: set) -> str:
    """Support persistent text instructions, not undeclared beta/tool semantics."""
    prefix = f'messages[{index}] role=system: '
    if index == 0 or not isinstance(source[index-1], dict) or source[index-1].get('role') != 'user':
        raise LocalError(prefix + 'must follow a user turn. Use top-level system for initial instructions.')
    if index+1 < len(source) and (not isinstance(source[index+1], dict) or source[index+1].get('role') != 'assistant'):
        raise LocalError(prefix + 'must be final or followed by an assistant turn.')
    if pending:
        raise LocalError(prefix + 'cannot interrupt pending tool results.')
    if item.get('clear_at', 'never') != 'never':
        raise LocalError(prefix + 'turn-scoped clear_at is not implemented; no instruction was silently removed.')
    if 'output_config' in item:
        raise LocalError(prefix + 'per-message output_config is not implemented.')
    content = item.get('content')
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        for block in content:
            if not isinstance(block, dict) or block.get('type') != 'text' or not isinstance(block.get('text'), str):
                kind = schema_label(block.get('type'), KNOWN_BLOCKS) if isinstance(block, dict) else '<not-an-object>'
                raise LocalError(prefix + f'unsupported content block {kind}. Only persistent text system messages are supported; no tools or content were dropped.')
        return '\n'.join(block['text'] for block in content)
    raise LocalError(prefix + 'content must be text or text blocks.')


def _thinking_signature(text):
    return 'kowalski-local-v1:' + hashlib.sha256(text.encode('utf-8')).hexdigest()


REASONING_HISTORY_MODES = ('latest', 'all')


def anthropic_to_openai(request: dict, *, alias: str, api_model: str,
                        reasoning_enabled=False, thinking_budget_tokens=0,
                        reasoning_history='latest') -> dict:
    """Convert an Anthropic request. Every thinking block is still validated against its local signature,
    but with reasoning_history='latest' only the most recent assistant turn's reasoning is forwarded to the
    native model; older turns' reasoning is not resent, which keeps long tool loops inside the context window."""
    if reasoning_history not in REASONING_HISTORY_MODES:
        raise LocalError('reasoning_history must be latest or all.')
    if request.get('model') != alias:
        raise LocalError(f'This session serves only {alias}; no alias/model fallback.', 404)
    thinking = request.get('thinking')
    if thinking is not None:
        expected = ({'type': 'enabled', 'budget_tokens': thinking_budget_tokens}
                    if reasoning_enabled else {'type': 'disabled'})
        if (not isinstance(thinking, dict) or thinking != expected
                or (reasoning_enabled and type(thinking.get('budget_tokens')) is not int)):
            raise LocalError('Thinking request must match the common configured mode and budget; adaptive reasoning is unsupported.')
    if request.get('context_management'):
        # The installed Claude client accompanies thinking with this explicit
        # retain-all directive. Our ON template preserves all validated thinking
        # history, so honor that exact no-op; actual edits remain unsupported.
        keep_all = {'edits': [{'type': 'clear_thinking_20251015', 'keep': 'all'}]}
        if not reasoning_enabled or request['context_management'] != keep_all:
            raise LocalError('Server-managed context editing is not implemented; no silent context reduction.')
    output_config = request.get('output_config') or {}
    if not isinstance(output_config, dict):
        raise LocalError('output_config must be an object.')
    if output_config.get('format'):
        raise NativeCapabilityError('output_config.format: structured outputs are not supported by this backend. '
                                    'No schema was discarded and no inference was submitted.', 'structured_outputs')
    if request.get('system') is not None:
        system = plain_text(request['system'])
    else:
        system = ''
    messages = [{'role': 'system', 'content': system}] if system else []
    source = request.get('messages')
    if not isinstance(source, list) or not source:
        raise LocalError('messages must be a nonempty list.')
    pending = set()
    latest_assistant = max((i for i, m in enumerate(source) if isinstance(m, dict) and m.get('role') == 'assistant'), default=-1)
    for index, item in enumerate(source):
        if not isinstance(item, dict):
            raise LocalError(f'Invalid Anthropic message at messages[{index}]: expected an object.')
        if item.get('role') not in ('user', 'assistant', 'system'):
            role_label = schema_label(item.get('role'), KNOWN_ROLES)
            raise LocalError(f'Invalid Anthropic message role at messages[{index}]: {role_label}. '
                             'Supported roles: user, assistant, text-only system. No role was coerced.')
        role = item['role']
        if role == 'system':
            messages.append({'role': 'system', 'content': system_message_text(item, index, source, pending)})
            continue
        blocks = item.get('content', '')
        if isinstance(blocks, str):
            if pending:
                raise LocalError('A tool result is required before continuing the conversation.')
            messages.append({'role': role, 'content': blocks})
            continue
        if not isinstance(blocks, list) or not all(isinstance(block, dict) for block in blocks):
            raise LocalError('Content blocks must be objects.')
        if role == 'assistant':
            if pending:
                raise LocalError('Assistant message before pending tool results.')
            text, calls, thoughts = [], [], []
            for block in blocks:
                if block.get('type') == 'text':
                    text.append(plain_text(block.get('text')))
                elif block.get('type') == 'tool_use':
                    if not isinstance(block.get('input'), dict) or not isinstance(block.get('name'), str) or not block.get('id'):
                        raise LocalError('Malformed assistant tool_use.')
                    if block['id'] in pending:
                        raise LocalError('Duplicate tool_use ID.')
                    pending.add(block['id'])
                    calls.append({'id': block['id'], 'type': 'function', 'function': {
                        'name': block['name'], 'arguments': json.dumps(block['input'])}})
                elif block.get('type') == 'thinking':
                    thought = block.get('thinking')
                    if (not reasoning_enabled or not isinstance(thought, str)
                            or block.get('signature') != _thinking_signature(thought)
                            or text or calls or thoughts):
                        raise LocalError('Thinking history must be one unchanged local reasoning block before assistant text/tools in an enabled session.')
                    thoughts.append(thought)
                else:
                    raise LocalError('Unsupported assistant content block: ' + schema_label(block.get('type'), KNOWN_BLOCKS))
            msg = {'role': 'assistant', 'content': '\n'.join(text) or None}
            if calls:
                msg['tool_calls'] = calls
            if thoughts and (reasoning_history == 'all' or index == latest_assistant):
                msg['reasoning_content'] = thoughts[0]
            messages.append(msg)
        else:
            text = []
            # Anthropic groups parallel results in one user message. OAI requires
            # individual tool messages BEFORE any accompanying user text.
            for block in blocks:
                if block.get('type') == 'tool_result':
                    ident = block.get('tool_use_id')
                    if ident not in pending:
                        raise LocalError('Unknown or duplicate tool_result ID.')
                    pending.remove(ident)
                    content = plain_text(block.get('content', ''))
                    if block.get('is_error'):
                        content = '[Tool execution error]\n' + content
                    messages.append({'role': 'tool', 'tool_call_id': ident, 'content': content})
                elif block.get('type') == 'text':
                    text.append(plain_text(block.get('text')))
                else:
                    raise LocalError('Unsupported user block: ' + schema_label(block.get('type'), KNOWN_BLOCKS))
            if pending:
                raise LocalError('Missing tool results.')
            if text:
                messages.append({'role': 'user', 'content': '\n'.join(text)})
    if pending:
        raise LocalError('Conversation ends before a required tool result.')
    tools = []
    raw_tools = request.get('tools') or []
    if not isinstance(raw_tools, list) or not all(isinstance(tool, dict) for tool in raw_tools):
        raise LocalError('Tools must be a list of objects.')
    for tool in raw_tools:
        if tool.get('type') not in (None, 'custom') or not isinstance(tool.get('input_schema'), dict):
            raise LocalError('Only explicitly defined client tools are supported; server tools are refused.')
        name = tool.get('name')
        if not isinstance(name, str) or not name:
            raise LocalError('Tool name is missing.')
        if tool.get('defer_loading'):
            raise LocalError('Deferred tool discovery is unsupported; disable tool search.')
        if any(t['function']['name'] == name for t in tools):
            raise LocalError('Duplicate tool name.')
        tools.append({'type': 'function', 'function': {'name': name, 'description': tool.get('description', ''),
                                                     'parameters': tool['input_schema']}})
    result = {'model': api_model, 'messages': messages, 'stream': False,
              'max_tokens': request.get('max_tokens', 1024)}
    if tools:
        result['tools'] = tools
    choice = request.get('tool_choice')
    if choice is not None:
        if not isinstance(choice, dict):
            raise LocalError('Invalid tool_choice.')
        kind = choice.get('type')
        if kind in ('auto', 'none'):
            result['tool_choice'] = kind
        elif kind == 'any':
            result['tool_choice'] = 'required'
        elif kind == 'tool' and any(t['function']['name'] == choice.get('name') for t in tools):
            result['tool_choice'] = {'type': 'function', 'function': {'name': choice['name']}}
        else:
            raise LocalError('Invalid tool_choice or unknown selected tool.')
    if request.get('stop_sequences'):
        result['stop'] = request['stop_sequences']
    from llmstack.generation_policy import SAMPLERS
    for key in SAMPLERS:
        if key in request:
            result[key] = request[key]
    return result


def openai_to_anthropic(response: dict, *, alias: str, allowed_tools: set[str], reasoning_enabled=False) -> dict:
    choices = response.get('choices')
    if not isinstance(choices, list) or len(choices) != 1:
        raise LocalError('Backend must return exactly one choice.', 502)
    choice = choices[0]
    if not isinstance(choice, dict) or not isinstance(choice.get('message'), dict):
        raise LocalError('Backend choice/message must be objects.', 502)
    message = choice['message']
    content = []
    thought = message.get('reasoning_content')
    if message.get('reasoning') or message.get('thinking'):
        # Only reasoning_content is a supported representation. Without thinking, any reasoning field is the same
        # unexpected-reasoning failure (and is classified before the representation is judged).
        if not reasoning_enabled:
            raise LocalError('Unexpected reasoning in the non-thinking baseline; inspect the backend template.', 502)
        raise LocalError('Unsupported native reasoning representation; no reasoning was discarded.', 502)
    if thought is not None:
        if not isinstance(thought, str):
            raise LocalError('Native reasoning_content must be a string.', 502)
        if thought:
            if not reasoning_enabled:
                raise LocalError('Unexpected reasoning in the non-thinking baseline; inspect the backend template.', 502)
            content.append({'type': 'thinking', 'thinking': thought, 'signature': _thinking_signature(thought)})
    text = message.get('content')
    if text:
        if not isinstance(text, str):
            raise LocalError('Unsupported backend content type.', 502)
        content.append({'type': 'text', 'text': text})
    calls = message.get('tool_calls') or []
    if not isinstance(calls, list) or not all(isinstance(c, dict) and isinstance(c.get('function'), dict) for c in calls):
        raise LocalError('Malformed native tool call list.', 502)
    reason = choice.get('finish_reason')
    if calls and reason == 'length':
        raise LocalError('Truncated tool call refused; increase no budget automatically.', 502)
    if calls and reason not in ('tool_calls', 'stop'):
        raise LocalError('Unsupported or incomplete backend finish_reason: ' + str(reason), 502)
    usage = response.get('usage')
    if not isinstance(usage, dict) or any(type(usage.get(k)) is not int or usage[k] < 0 for k in ('prompt_tokens', 'completion_tokens')):
        raise LocalError('Backend omitted valid usage counts; none were invented.', 502)
    ids = set()
    for call in calls:
        fn = call.get('function') or {}
        if call.get('type') != 'function':
            raise LocalError('Backend tool call type is not function; no call forwarded.', 502)
        name = fn.get('name')
        if not isinstance(name, str) or name not in allowed_tools:
            details = tool_selection_evidence(response, allowed_tools)
            details.update(code='unadvertised_tool', native_response_completed=True,
                           tool_calls_forwarded=False, automatic_retry=False)
            selected = json.dumps(details['unadvertised_tool_names'][:4], ensure_ascii=True)
            advertised = json.dumps(details['advertised_tool_names'][:8], ensure_ascii=True)
            raise ToolContractError(
                'Tool contract rejected: backend selected an unadvertised tool. '
                f'Selected={selected}; advertised={advertised}. '
                'No tool call was forwarded. Exit Claude, inspect the names, then run '
                'bash bin/kowalski.bash probe before a deliberate new attempt.', details)
        try:
            args = json.loads(fn['arguments']) if isinstance(fn.get('arguments'), str) else fn['arguments']
        except (ValueError, KeyError, TypeError) as e:
            raise LocalError('Malformed tool arguments; no repair or execution attempted.', 502) from e
        if not isinstance(args, dict):
            raise LocalError('Tool arguments must be an object.', 502)
        ident = call.get('id') or ('toolu_' + uuid.uuid4().hex)
        if ident in ids:
            raise LocalError('Duplicate backend tool-call IDs.', 502)
        ids.add(ident)
        content.append({'type': 'tool_use', 'id': ident, 'name': fn['name'], 'input': args})
    reason = choice.get('finish_reason')
    if reason == 'length':
        if calls:
            raise LocalError('Truncated tool call refused; increase no budget automatically.', 502)
        stop = 'max_tokens'
    elif calls and reason in ('tool_calls', 'stop'):
        stop = 'tool_use'
    elif not calls and reason == 'stop':
        if not text:
            raise EmptyCompletionError('Completed reasoning without a final answer or tool call.', 502)
        stop = 'end_turn'
    else:
        raise LocalError('Unsupported or incomplete backend finish_reason: ' + str(reason), 502)
    if not content:
        raise LocalError('Empty backend answer.', 502)
    return {'id': 'msg_' + uuid.uuid4().hex, 'type': 'message', 'role': 'assistant', 'model': alias,
            'content': content, 'stop_reason': stop, 'stop_sequence': None,
            'usage': {'input_tokens': usage.get('prompt_tokens', 0), 'output_tokens': usage.get('completion_tokens', 0)}}


def sse_events(message: dict):
    start = dict(message, content=[], stop_reason=None, stop_sequence=None,
                 usage={'input_tokens': message['usage']['input_tokens'], 'output_tokens': 0})
    yield 'message_start', {'type': 'message_start', 'message': start}
    for index, block in enumerate(message['content']):
        if block['type'] == 'thinking':
            yield 'content_block_start', {'type': 'content_block_start', 'index': index,
                                          'content_block': {'type': 'thinking', 'thinking': ''}}
            yield 'content_block_delta', {'type': 'content_block_delta', 'index': index,
                                          'delta': {'type': 'thinking_delta', 'thinking': block['thinking']}}
            yield 'content_block_delta', {'type': 'content_block_delta', 'index': index,
                                          'delta': {'type': 'signature_delta', 'signature': block['signature']}}
        elif block['type'] == 'text':
            yield 'content_block_start', {'type': 'content_block_start', 'index': index, 'content_block': {'type': 'text', 'text': ''}}
            yield 'content_block_delta', {'type': 'content_block_delta', 'index': index, 'delta': {'type': 'text_delta', 'text': block['text']}}
        else:
            yield 'content_block_start', {'type': 'content_block_start', 'index': index,
                                          'content_block': dict(block, input={})}
            yield 'content_block_delta', {'type': 'content_block_delta', 'index': index,
                                          'delta': {'type': 'input_json_delta', 'partial_json': json.dumps(block['input'])}}
        yield 'content_block_stop', {'type': 'content_block_stop', 'index': index}
    yield 'message_delta', {'type': 'message_delta', 'delta': {'stop_reason': message['stop_reason'], 'stop_sequence': None},
                           'usage': {'output_tokens': message['usage']['output_tokens']}}
    yield 'message_stop', {'type': 'message_stop'}
