#!/usr/bin/env python3
"""Test-only file-tool executor using the real local Anthropic gateway."""
import sys,json,os,urllib.request,urllib.error
from pathlib import Path
if '--version' in sys.argv:print('2.1.293 SYNTHETIC CLAUDE');raise SystemExit(0)
prompt=sys.argv[sys.argv.index('-p')+1]
headers={'Authorization':'Bearer '+os.environ['ANTHROPIC_AUTH_TOKEN'],'Content-Type':'application/json'}
for line in os.environ['ANTHROPIC_CUSTOM_HEADERS'].splitlines():
 key,_,value=line.partition(':');headers[key]=value.strip()
payload={'model':os.environ['ANTHROPIC_MODEL'],'max_tokens':512,'messages':[{'role':'user','content':prompt}],
 'tools':[{'name':'Write','description':'Synthetic file write','input_schema':{'type':'object','properties':{'file_path':{'type':'string'},'content':{'type':'string'}},'required':['file_path','content']}}]}
try:
 req=urllib.request.Request(os.environ['ANTHROPIC_BASE_URL']+'/v1/messages',data=json.dumps(payload).encode(),headers=headers)
 with urllib.request.urlopen(req,timeout=20) as r:response=json.load(r)
 for block in response['content']:
  if block['type']=='tool_use':
   assert block['name']=='Write';args=block['input'];assert args['file_path']=='value.py'
   Path('value.py').write_text(args['content'])
 print(json.dumps({'type':'result','subtype':'success','is_error':False,'result':'KowalskiStatus: changed'}))
except urllib.error.HTTPError as e:
 print(json.dumps({'type':'result','subtype':'error_during_execution','is_error':True,'error':e.read().decode()}))
 raise SystemExit(1)
