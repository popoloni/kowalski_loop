#!/usr/bin/env python3
"""Synthetic ASGI+HTTPX transport, not Headroom compression or model inference."""
import sys,os,argparse,json
if '--help' in sys.argv:
 print('--host --port --no-telemetry --log-file --code-aware --backend --openai-api-url --no-cache --retry-max-attempts --no-ccr-inject-tool --no-ccr-marker --no-read-lifecycle');raise SystemExit
import uvicorn,httpx
from fastapi import FastAPI,Request
from fastapi.responses import JSONResponse
p=argparse.ArgumentParser()
p.add_argument('proxy')
for k in ['host','backend','openai-api-url','log-file','retry-max-attempts']:p.add_argument('--'+k)
p.add_argument('--port',type=int)
for k in ['no-cache','no-telemetry','code-aware','no-ccr-inject-tool','no-ccr-marker','no-read-lifecycle']:p.add_argument('--'+k,action='store_true')
a=p.parse_args();app=FastAPI()
@app.get('/health')
async def health():return {'synthetic':True}
@app.post('/v1/chat/completions')
async def post(request:Request):
 if a.backend!='anthropic':return JSONResponse({'error':'provider path'},401)
 if request.headers.get('X-Headroom-Proxy-Token')!=os.environ['HEADROOM_PROXY_TOKEN']:
  return JSONResponse({'error':'missing proxy auth'},401)
 data=await request.json()
 async with httpx.AsyncClient(trust_env=False,timeout=10) as client:
  response=await client.post(a.openai_api_url+'/v1/chat/completions',json=data,headers={'Authorization':request.headers['Authorization']})
 return JSONResponse(response.json(),response.status_code)
uvicorn.run(app,host=a.host,port=a.port,workers=1,access_log=False)
