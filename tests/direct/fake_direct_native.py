"""Synthetic native server. Never used by a production model profile."""
import argparse,json,re,uuid
from http.server import BaseHTTPRequestHandler,HTTPServer
from pathlib import Path
p=argparse.ArgumentParser();p.add_argument('--port',type=int);p.add_argument('--model');p.add_argument('--scenario',default='ok');args=p.parse_args()
seen={}
class Handler(BaseHTTPRequestHandler):
 def send(self,data,status=200):
  data=json.dumps(data).encode();self.send_response(status);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
 def do_GET(self):self.send({'data':[{'id':args.model}]})
 def do_POST(self):
  req=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
  texts='\n'.join(m.get('content','') or '' for m in req['messages']);m=re.search(r'REGION (\w+)',texts)
  content='READY';finish='stop';model=args.model
  if m:
   key=m.group(1);seen[key]=seen.get(key,0)+1;content=(Path(__file__).parent/'reference'/(key+'.js')).read_text()
   if args.scenario=='truncated' or (args.scenario=='truncated_movement' and key=='movement'):content=content[:80];finish='length'
   if args.scenario=='wrong_model':model='unexpected-model'
   if args.scenario=='fences_always' or (args.scenario=='fences_once' and seen[key]==1):content='```javascript\n'+content+'```'
  self.send({'id':'synthetic-'+uuid.uuid4().hex,'model':model,'object':'chat.completion','system_fingerprint':'SYNTHETIC-no-inference',
   'choices':[{'message':{'role':'assistant','content':content},'finish_reason':finish}],
   'usage':{'prompt_tokens':50,'completion_tokens':max(1,len(content)//4),'total_tokens':50+max(1,len(content)//4),'prompt_tokens_details':{'cached_tokens':0}}})
HTTPServer(('127.0.0.1',args.port),Handler).serve_forever()
