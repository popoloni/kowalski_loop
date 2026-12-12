"""Candidate staging. Never write a truncated answer over a working application."""
from __future__ import annotations
import hashlib
import re
from pathlib import Path
from llmstack.m4.common import LocalError

# Content validation is NOT a security sandbox. The browser isolation is separate.
def region_text(response, max_bytes=8192):
    try:
        choices=response['choices']
        if not isinstance(choices,list) or len(choices)!=1: raise ValueError()
        c=choices[0];m=c['message'];s=m.get('content')
    except (KeyError,TypeError,ValueError):
        raise LocalError('Malformed direct completion; original response retained.',422)
    if c.get('finish_reason')!='stop':
        raise LocalError('Direct generation did not finish normally. No continuation and no artifact promotion.',422)
    if m.get('tool_calls') or any(m.get(k) for k in ('reasoning','reasoning_content','thinking')):
        raise LocalError('Direct output must be code only, not tools or reasoning.',422)
    if not isinstance(s,str) or not s.strip():raise LocalError('Empty direct output.',422)
    s=s.strip()+'\n'
    if len(s.encode())>max_bytes:raise LocalError('Region exceeds configured byte ceiling.',422)
    if '```' in s or re.search(r'</?\s*(?:script|html|iframe)\b',s,re.I):
        raise LocalError('Return only raw JavaScript for the named region, not fences or a complete HTML page.',422)
    if '\x00' in s or re.search(r'(.)\1{255,}',s):raise LocalError('Invalid or severely repetitive direct output.',422)
    if re.search(r'(?m)^\s*//\s*(?:BEGIN|END)\s',s):raise LocalError('Region boundary injection rejected.',422)
    return s


def safe_new_directory(parent:Path,name:str):
    parent=Path(parent)
    # Refuse symlinks in ANY existing parent, not only the final target.
    for path in [parent,*parent.parents]:
        if path.is_symlink(): raise LocalError('Refusing symlinked output parent: '+str(path))
    parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    target=parent/name
    target.mkdir(mode=0o700,exist_ok=False)
    return target


def exclusive_text(path:Path,text:str):
    import os
    if path.is_symlink():raise LocalError('Refusing symlinked artifact.')
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'w',encoding='utf-8') as f:f.write(text)


def text_hash(s):return hashlib.sha256(s.encode()).hexdigest()
