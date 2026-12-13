import json,sys
for l in open(sys.argv[1]):
    try: e=json.loads(l)
    except: continue
    t=e.get('type')
    if t=='tool_execution_start': print('TOOL', e.get('toolName'), json.dumps(e.get('args'))[:160])
    if t=='tool_execution_end' and e.get('isError'): print('  ERR', json.dumps(e.get('result'))[:300])
    if t=='agent_end':
        m=e['messages'][-1]; print('FINAL', ''.join(c.get('text','') for c in m['content'] if c.get('type')=='text')[:1200])
