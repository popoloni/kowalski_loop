"""Read only this session's Headroom counters. Missing is not zero savings."""
import json
from pathlib import Path

def read_metrics(cfg,session):
    h=session.get('headroom') or {}
    if not h.get('enabled'):return None
    expected=Path(cfg['log_dir'])/('headroom-'+session['session_id']+'-traffic.jsonl')
    result={'scope':'last up to 256 KiB of session Headroom traffic; reported counters, not native GPU timing',
            'available':False,'records':0,'original_tokens':None,'optimized_tokens':None,'saved_tokens':None,'output_tokens':None,'cache_hits':None}
    if h.get('traffic_log')!=str(expected) or expected.is_symlink():return result
    try:
        with expected.open('rb') as stream:
            stream.seek(0,2);size=stream.tell();stream.seek(max(0,size-262144));lines=stream.read().decode('utf-8',errors='replace').splitlines()
        valid=[]
        for line in lines:
            try:row=json.loads(line)
            except ValueError:continue
            if not isinstance(row,dict):continue
            ident=row.get('model')
            if ident is not None and ident not in (cfg['active_model'],cfg['models'][cfg['active_model']]['api_model']):continue
            if any(type(row.get(k)) is int and row[k]>=0 for k in ['input_tokens_original','input_tokens_optimized','tokens_saved']):valid.append(row)
        result['records']=len(valid);result['available']=bool(valid)
        for source,dest in [('input_tokens_original','original_tokens'),('input_tokens_optimized','optimized_tokens'),('tokens_saved','saved_tokens'),('output_tokens','output_tokens')]:
            values=[row[source] for row in valid if type(row.get(source)) is int and row[source]>=0]
            result[dest]=sum(values) if values else None
            result[dest+'_samples']=len(values)
        hits=[row['cache_hit'] for row in valid if type(row.get('cache_hit')) is bool]
        result['cache_hits']=sum(hits) if hits else None
        result['cache_hit_samples']=len(hits)
    except OSError:pass
    return result
