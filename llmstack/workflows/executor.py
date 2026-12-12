"""Original Executor contract; transport is the selected managed local session.

The original choose_executor, gates, GitManager and modes are reused. No Pac-Man
scaffold runner substitutes for the generic direct/file or Claude/edit executor.
"""
from __future__ import annotations
import json
import os
from pathlib import Path
import re
import time
from llmstack.core.executors import Executor
from llmstack.core.gates import verify,verify_detailed
from llmstack.core.safety import confined_path
from llmstack.m4.common import LocalError,write_json,stamp
from llmstack.managed_control import session_request,attach


def _tool_contract_feedback(status, configured_tools):
    """Explain a rejected selection using bounded names, never tool bodies."""
    from llmstack.m4.protocol import diagnostic_tool_name

    def names(value):
        if not isinstance(value, list):
            return None
        return json.dumps([diagnostic_tool_name(item) for item in value[:8]], ensure_ascii=True)

    text = ('Completed tool-contract failure. No rejected tool was forwarded. '
            'Configured tools for this attempt: ' + (names(configured_tools) or 'unavailable') + '. '
            'Use only tools advertised for this request; do not invent unavailable tools. '
            'Return the final explanation in chat. Put an explanation in a file only when the task explicitly requests a separate report file.')
    response = status.get('last_native_response') if isinstance(status, dict) else None
    selection = response.get('tool_selection') if isinstance(response, dict) else None
    if isinstance(selection, dict):
        for key, label in (('advertised_tool_names', 'Last request advertised'),
                           ('selected_tool_names', 'Native selection'),
                           ('unadvertised_tool_names', 'Rejected unadvertised names')):
            value = names(selection.get(key))
            if value is not None:
                text += ' ' + label + ': ' + value + '.'
    return text


class ManagedExecutor(Executor):
    def __init__(self,config,dev_root,git_manager,services,**kwargs):
        super().__init__(config,dev_root,git_manager,model_name=services.active_model_name,
                         model_target=services.active_model_name,
                         direct_url=config['inference_chat_url'])
        self.services=services;self.native_cfg=services.cfg
        self.artifacts=Path(config['_attempt_artifacts']);self.artifacts.mkdir(parents=True,exist_ok=True)
        self.last_attempt=None

    def choose_executor(self, task):
        # Also validate tasks arriving later via the original continuous/watch queue.
        from .runner import validate_task
        validate_task(task, self.dev_root)
        return super().choose_executor(task)

    def _folder(self,task,attempt,kind):
        ident=re.sub(r'[^A-Za-z0-9_.-]','_',str(task.get('id','task')))[:80]
        p=self.artifacts/(stamp()+'-'+ident+'-'+kind+'-'+str(attempt));p.mkdir()
        self.last_attempt=p
        return p

    def _post_chat(self,messages,max_tokens):
        r=session_request(self.native_cfg,'/v1/chat/completions',{
            'model':self.model_name,'messages':messages,'max_tokens':min(max_tokens,self.native_cfg['output_tokens']),
            'temperature':.2,'stream':False})
        if self.last_attempt:write_json(self.last_attempt/'native-response.json',r)
        choice=r['choices'][0]
        if choice.get('message',{}).get('tool_calls'):raise LocalError('Direct executor does not execute tool calls.',422)
        return choice['message'].get('content') or '',choice.get('finish_reason')

    def run_direct_task(self,task,attempt=1):
        folder=self._folder(task,attempt,'direct');root=Path(self.dev_root)
        out=confined_path(self.dev_root,task['file'])
        contexts=[]
        for name in task.get('context',[]):
            p=confined_path(self.dev_root,name)
            if os.path.isfile(p) and p.stat().st_size>131072:
                task['_verify_feedback']='Context file exceeds the bounded direct read size (128 KiB); use scoped agent edits.'
                return 'CONTEXT_LIMIT'
            if os.path.isfile(p):contexts.append('\n--- '+name+' ---\n'+Path(p).read_text())
        prompt=task['prompt']+('\nRelevant existing files:'+''.join(contexts) if contexts else '')+self._retry_feedback_note(task)
        prompt+='\nReturn only the COMPLETE contents of '+task['file']+'. No fences or explanation. Preserve existing behavior. Keep the complete file compact.'
        messages=[{'role':'system','content':'You are a precise code generator. Return a complete raw file, no tool calls.'},{'role':'user','content':prompt}]
        write_json(folder/'request.json',{'model':self.model_name,'messages':messages,'output_tokens':task.get('max_tokens',self.native_cfg['output_tokens'])})
        try:
            self.services.check_before_attempt(require_tools=False)
            text,finish=self._post_chat(messages,task.get('max_tokens',self.native_cfg['output_tokens']))
        except LocalError as e:
            task['_verify_feedback']=str(e)
            if e.status>=500:raise  # timeout/in-flight uncertainty is not a mode switch
            return 'CONTEXT_LIMIT' if 'prompt is too long' in str(e) else 'FORMAT_ERROR'
        if finish=='length':
            task['_verify_feedback']='Output limit reached; incomplete file was not written. Use a smaller complete artifact or agent edits.'
            return 'OUTPUT_LIMIT'
        if finish!='stop' or not text.strip():
            task['_verify_feedback']='Direct response did not complete with file content.';return 'BAD_OUTPUT'
        code=self._strip_fences(text)
        corrupt=self._detect_extreme_direct_degeneracy(code)
        if corrupt:task['_verify_feedback']=corrupt;return 'VERIFY_FAILED'
        Path(out).parent.mkdir(parents=True,exist_ok=True);Path(out).write_text(code)
        return 'OK' if verify(task,self.dev_root,self.git_manager,self.config) else 'VERIFY_FAILED'

    def review_chat(self, payload):
        return session_request(self.native_cfg, '/v1/chat/completions', payload)

    def run_direct_context_fallback(self,task,attempt=1):
        # Supervisor accounts this as a new attempt, with the same gates.
        return self.run_direct_task(task,attempt)

    def execute_task(self,task,attempt=1,resuming=False):
        try:self.services.check_before_attempt(require_tools=True)
        except LocalError as e:
            if e.status>=500:raise
            task["_verify_feedback"]=str(e)
            return "FORMAT_ERROR"
        if not self.native_cfg['workflow']['allow_agent_edits']:
            raise LocalError('Unattended Claude edits need workflow.allow_agent_edits=true in the common config.')
        folder=self._folder(task,attempt,'agent')
        from llmstack.m4.claude import run_claude
        cfg=dict(self.native_cfg)
        tools=task.get('tools',cfg['claude_tools'])
        if not isinstance(tools,list) or not set(tools)<=set(cfg['claude_tools']):raise LocalError('Task tools may narrow, not widen, configured Claude tools.')
        cfg['claude_tools']=tools
        cfg['claude_timeout_seconds']=min(cfg['claude_timeout_seconds'],self.config['task_timeout'])
        prompt=task['prompt']+self._retry_feedback_note(task)
        if task.get('file'):prompt+='\nChange only '+task['file']+'. Preserve other files and tests.'
        if resuming:prompt+='\nThere is saved WIP from this task. Inspect it and finish rather than duplicate it.'
        prompt+='\nMake a small complete change then stop. Do not claim external tests ran. Final status: KowalskiStatus: changed OR already_done OR blocked.'
        (folder/'prompt.txt').write_text(prompt)
        result=run_claude(cfg,self.model_name,Path(self.dev_root),prompt=prompt,artifacts=folder,accept_edits=True)
        if result.get('timed_out'):
            raise LocalError('Claude attempt timed out; inspect/restart rather than automatically resubmit unknown inference.',503)
        stdout=(folder/'claude-stdout.json').read_text(errors='replace')
        stderr=(folder/'claude-stderr.txt').read_text(errors='replace')
        # Re-check native state after the CLI has returned. Completed protocol
        # errors may fall back to direct; worker/transport uncertainty may not.
        try:status=attach(self.native_cfg)
        except LocalError as e:
            if e.status>=500:raise
            task['_verify_feedback']=str(e);return 'FORMAT_ERROR'
        if status.get('tool_contract_blocked'):
            task['_verify_feedback']=_tool_contract_feedback(status, tools)
            return 'FORMAT_ERROR'
        return self._evaluate(stdout,stderr,task)
