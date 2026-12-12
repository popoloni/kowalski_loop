"""Synthetic native model response fixtures; never a model score."""
import argparse,json
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
p=argparse.ArgumentParser();p.add_argument('--port',type=int);p.add_argument('--alias');a=p.parse_args()
class Handler(BaseHTTPRequestHandler):
 def log_message(self,*a):pass
 def send(self,data):
  data=json.dumps(data).encode();self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
 def do_GET(self):self.send({'data':[{'id':a.alias}]})
 def do_POST(self):
  b=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
  if self.path.endswith('input_tokens'):self.send({'input_tokens':50});return
  text=' '.join(str(m.get('content','')) for m in b['messages']);tools=b.get('tools') or [];name=None;args={};finish='stop'
  if 'OK-9X4' in text:content='OK-9X4'
  elif 'lookup_order' in text:name='lookup_order';args={'order_id':'ORD-27A9'};content=None
  elif 'READY' in text:content='READY'
  elif 'BUILD_VALUE' in text:
   if tools:
    name='Unavailable' if 'AGENT_FIRST_FALLBACK' in text else 'Write';args={'file_path':'value.py','content':'VALUE = 1\n'};content=None
   else:content='VALUE = 1\n' if 'AGENT_FIRST_FALLBACK' in text or 'GOOD_DIRECT' in text else 'VALUE = 0\n'
  else:content='Synthetic fixed reply'
  msg={'role':'assistant','content':content}
  if name:finish='tool_calls';msg['tool_calls']=[{'id':'synthetic-call','type':'function','function':{'name':name,'arguments':json.dumps(args)}}]
  self.send({'model':a.alias,'choices':[{'message':msg,'finish_reason':finish}],'usage':{'prompt_tokens':50,'completion_tokens':8,'total_tokens':58,'prompt_tokens_details':{'cached_tokens':0}}})
ThreadingHTTPServer(('127.0.0.1',a.port),Handler).serve_forever()
