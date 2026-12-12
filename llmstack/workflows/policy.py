"""Finite executor transitions; no model switch or memory-budget escalation."""
from .config import normalize_retry

def next_executor_for(task,outcome,current,base,switches):
    policy=normalize_retry({**base,**task.get('retry_policy',{})})
    if switches>=policy['max_switches']:return current
    if outcome not in policy['outcomes']:return current
    if current=='direct' and policy['direct_to_agent']:return 'agent'
    fallback=task.get('on_format_error')=='direct_context_fallback' and outcome=='FORMAT_ERROR'
    if current=='agent' and task.get('file') and (policy['agent_to_direct'] or fallback):return 'direct'
    return current
