"""Synthetic native HTTP fixture; no model inference, no external network."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import argparse
import json
import os
from pathlib import Path
import copy
import threading
import time

p=argparse.ArgumentParser();p.add_argument('--port',type=int);p.add_argument('--alias');a=p.parse_args()

replay_path=os.environ.get('KOWALSKI_TEST_REPLAY_FILE')
replay=json.loads(Path(replay_path).read_text())['records'] if replay_path else []
selected='qwen38-iq2s' if a.alias=='qwen38-iq2s' else 'bonsai-ternary'
replay=[r for r in replay if r['profile']==selected]
seen={}

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*a): pass
    def send(self,data,status=200):
        raw=json.dumps(data).encode();self.send_response(status);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
    def do_GET(self): self.send({'data':[{'id':a.alias}]})
    def do_POST(self):
        body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        if self.path.endswith('input_tokens'):
            self.send({'input_tokens':50});return
        matches=[r for r in replay if r['request']['messages']==body.get('messages')]
        if matches:
            key=json.dumps(body['messages'],sort_keys=True)
            index=seen.get(key,0);seen[key]=index+1
            if index>=len(matches):self.send({'error':'Replay exhausted'},500);return
            response=copy.deepcopy(matches[index]['response'])
            response['model']=a.alias  # Local path remapping, no token/timing edits.
            self.send(response);return
        text=' '.join(str(m.get('content','')) for m in body.get('messages',[]))
        if 'EXIT_PROCESS' in text:
            os._exit(17)
        if 'FAIL_WORKER' in text:
            print('mlx_lm.server generation thread died: SYNTHETIC TEST',flush=True)
            time.sleep(3);return
        if 'SLOW_TEST' in text: time.sleep(0.5)
        tool=None;finish='stop'
        if 'OK-9X4' in text:content='OK-9X4'
        elif 'lookup_order' in text:
            content=None;finish='tool_calls';tool=[{'id':'test-call','type':'function','function':{'name':'lookup_order','arguments':'{"order_id":"ORD-27A9"}'}}]
        elif 'READY' in text:content='READY'
        elif 'fixture-reasoning' in text:content='{"action":"final_answer"}'
        else:content='Synthetic local completion'
        msg={'role':'assistant','content':content}
        if tool:msg['tool_calls']=tool
        response={'model':a.alias,'system_fingerprint':'SYNTHETIC-'+selected,
                  'choices':[{'message':msg,'finish_reason':finish}],
                  'usage':{'prompt_tokens':50,'completion_tokens':8,'total_tokens':58,'prompt_tokens_details':{'cached_tokens':0}}}
        if selected=='qwen38-iq2s':response['timings']={'predicted_per_second':7.5,'prompt_ms':25.0,'predicted_ms':100.0}
        self.send(response)

class TestServer(ThreadingHTTPServer):
    allow_reuse_address=True
TestServer(('127.0.0.1',a.port),Handler).serve_forever()
