"""Generate auditable dashboard previews without models.

Runs the real controller/gateway/dashboard against an explicitly synthetic local
native process replaying historical Mac response records. No native MLX/Metal
inference, Claude executable, external network, or model download is involved.
Requires the test dependencies. Run from the repository with:
  python validation/replay_dashboards.py
"""
from pathlib import Path
import sys
import json
import os
import tempfile
import copy
import hashlib
import io
import re

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT));sys.path.insert(0,str(ROOT/'tests/unified'))
from test_unified import running
from llmstack.managed_config import default_config, write_config, load_config
from llmstack.managed_control import attach, session_request
from llmstack.tools.dflash_dashboard import ManagedMonitor
from rich.console import Console
from rich.panel import Panel
from rich.text import Text
import socket

def free_port():
    with socket.socket() as s:s.bind(('127.0.0.1',0));return s.getsockname()[1]


def main():
    fixture=ROOT/'tests/audit/fixtures/native-response-replay.json'
    os.environ['KOWALSKI_TEST_REPLAY_FILE']=str(fixture)
    records=json.loads(fixture.read_text())['records']
    output=ROOT/'validation/audit';output.mkdir(parents=True,exist_ok=True)
    reports=[]
    for profile in ('bonsai-ternary','qwen38-iq2s'):
        with tempfile.TemporaryDirectory(prefix='kowalski-dashboard-replay-') as directory:
            temp=Path(directory);raw=default_config(temp/'lab',temp/'llama')
            raw['active_model']=profile;raw['inference_port']=free_port();raw['gateway_port']=free_port()
            raw['log_dir']=str(temp/'logs');raw['session']['state_dir']=str(temp/'state');raw['dashboard']['auto_start']=False
            path=temp/'llmstack_config.json';write_config(path,raw,exclusive=True);cfg=load_config(path)
            rows=[r for r in records if r['profile']==profile]
            with running(cfg):
                sid=attach(cfg,require_tools=True)['session_id']
                checks=[]
                for r in rows:
                    reply=session_request(cfg,'/v1/chat/completions',dict(r['request'],model=profile))
                    assert reply['usage']==r['response']['usage']
                    assert reply.get('timings')==r['response'].get('timings')
                    checks.append({'source':r['source'],'line':r['source_line'],'response_id':reply.get('id'),'usage_preserved':True,'timings_preserved':True})
                monitor=ManagedMonitor(path);snapshot=monitor.verify()
                assert snapshot['verification']['passed'],snapshot['verification']
                (output/f'{profile}-snapshot.json').write_text(json.dumps(snapshot,indent=2)+'\n')
                display=copy.deepcopy(snapshot)
                # Do not present a Linux fake-server RSS measurement as Apple/model RAM.
                display['memory']={}
                display['requests']=[r for r in display['requests'] if not str(r.get('native_fingerprint','')).startswith('SYNTHETIC')]
                display['session']['last_error']='REPLAY ONLY: Linux harness memory omitted; wall time is replay overhead, not historical Mac latency.'
                for width,height,suffix in [(170,53,'wide'),(110,48,'compact')]:
                    console=Console(record=True,file=io.StringIO(),width=width,height=height,force_terminal=True,color_system='truecolor')
                    console.print(Panel(Text('REPLAY VERIFICATION — real historical response fields, synthetic native process. No live model inference.'),title='Audit scope'))
                    console.print(monitor.render(display,width=width,height=height))
                    console.save_html(str(output/f'{profile}-{suffix}.html'),clear=False)
                    svg=console.export_svg(title='Kowalski — REPLAY AUDIT, not live inference',clear=False)
                    svg=re.sub(r'@font-face\s*\{.*?\}', '', svg, flags=re.S).replace('font-family: Fira Code, monospace;', 'font-family: \"DejaVu Sans Mono\", monospace;')
                    (output/f'{profile}-{suffix}.svg').write_text(svg)
                    console.save_text(str(output/f'{profile}-{suffix}.txt'),clear=False)
                reports.append({'profile':profile,'historical_records':len(rows),'checks':checks,'live_controller_verification':snapshot['verification'],
                    'fake_model':True,'token_counter_stubbed':True,'preflight_stubbed':True,'new_inference':False})
    (output/'response-replay-report.json').write_text(json.dumps({'source_fixture_sha256':hashlib.sha256(fixture.read_bytes()).hexdigest(),'profiles':reports},indent=2)+'\n')
    print('Replayed 18 historical records through real local controller/gateway/dashboard; both read-only consistency checks passed. No new inference.')

if __name__=='__main__':main()
