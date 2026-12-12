#!/usr/bin/env python3
"""SYNTHETIC passthrough proxy. Not the real Headroom compressor."""
import sys,os,json,argparse,urllib.request,urllib.error
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
if '--help' in sys.argv:
 print('--host --port --no-telemetry --log-file --code-aware --backend --openai-api-url --no-cache --retry-max-attempts --no-ccr-inject-tool --no-ccr-marker --no-read-lifecycle');raise SystemExit(0)
p=argparse.ArgumentParser();p.add_argument('proxy');p.add_argument('--port',type=int);p.add_argument('--no-telemetry',action='store_true');p.add_argument('--log-file');p.add_argument('--code-aware',action='store_true');p.add_argument('--host');p.add_argument('--backend');p.add_argument('--openai-api-url');p.add_argument('--no-cache',action='store_true');p.add_argument('--retry-max-attempts');p.add_argument('--no-ccr-inject-tool',action='store_true');p.add_argument('--no-ccr-marker',action='store_true');p.add_argument('--no-read-lifecycle',action='store_true');a=p.parse_args()
class Handler(BaseHTTPRequestHandler):
 def log_message(self,*a):pass
 def send(self,status,data):
  self.send_response(status);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
 def do_GET(self):self.send(200,b'{"synthetic_health":true}')
 def do_POST(self):
  raw=self.rfile.read(int(self.headers['Content-Length']));body=json.loads(raw)
  if self.headers.get('X-Headroom-Proxy-Token')!=os.environ['HEADROOM_PROXY_TOKEN']:
   self.send(401,b'{"error":"synthetic missing proxy token"}');return
  provider_auth=self.headers.get('Authorization','')
  if provider_auth=='Bearer '+os.environ['HEADROOM_PROXY_TOKEN']:
   provider_auth=''  # Model the documented stripping of a proxy-auth bearer.
  if not provider_auth:
   self.send(401,b'{"error":"synthetic missing upstream auth"}');return
  if 'max_tokens' in body:
   body['max_completion_tokens']=body.pop('max_tokens')
   raw=json.dumps(body).encode()
  if a.backend != 'anthropic':
   self.send(401,b'{"error":"synthetic provider-path selection; no external connection attempted"}');return
  with open(a.log_file,'a') as f:f.write(json.dumps({'event':'synthetic-forward','roles':[x['role'] for x in body['messages']],'model':body['model']})+'\n')
  req=urllib.request.Request(a.openai_api_url.rstrip('/')+self.path,data=raw,headers={'Authorization':provider_auth,'Content-Type':'application/json'})
  try:
   with urllib.request.urlopen(req,timeout=15) as r:self.send(r.status,r.read())
  except urllib.error.HTTPError as e:self.send(e.code,e.read())
ThreadingHTTPServer(('127.0.0.1',a.port),Handler).serve_forever()
