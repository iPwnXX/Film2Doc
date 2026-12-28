"""Per-call stdio MCP server. Exposes only the prepared WAV pieces. Never accepts paths."""
import base64, json, sys
from pathlib import Path
wavs=sorted(Path(__file__).parent.glob('input-*.wav'))
for line in sys.stdin:
    req=json.loads(line)
    if 'id' not in req: continue
    name=req.get('method')
    msg=dict(jsonrpc='2.0',id=req['id'])
    if name=='initialize':
        msg['result']=dict(protocolVersion=req['params']['protocolVersion'],capabilities=dict(tools={}),serverInfo=dict(name='ear',version='1.0'))
    elif name=='tools/list':
        msg['result']=dict(tools=[dict(name='hear_clip',description='Return one piece of the original audio clip. No transcript or images.',inputSchema=dict(type='object',properties=dict(part=dict(type='integer',minimum=1,maximum=len(wavs))),required=['part'],additionalProperties=False),annotations=dict(readOnlyHint=True,destructiveHint=False,openWorldHint=False))])
    elif name=='tools/call' and req['params']['name']=='hear_clip':
        n=req['params'].get('arguments',{}).get('part')
        if type(n) is int and 1<=n<=len(wavs):
            msg['result']=dict(content=[dict(type='audio',mimeType='audio/wav',data=base64.b64encode(wavs[n-1].read_bytes()).decode())])
        else:msg['error']=dict(code=-32602,message=f'part must be 1..{len(wavs)}')
    elif name=='ping':msg['result']={}
    else:msg['error']=dict(code=-32601,message='No such method')
    print(json.dumps(msg),flush=True)
