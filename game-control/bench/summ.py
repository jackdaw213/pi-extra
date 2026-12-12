import json,sys,collections
p=sys.argv[1]
starts=collections.Counter(); bad_bash=[]; cul=[]; ds_err=0; ds_ok=0
for l in open(p):
    try: e=json.loads(l)
    except: continue
    if e.get('type')=='tool_execution_start':
        n=e.get('toolName'); starts[n]+=1
        a=e.get('args') or {}
        if n=='bash' and not str(a.get('command','')).strip().split(' ')[0].endswith('/bin/host-run'): bad_bash.append(str(a.get('command'))[:120])
        if n and n.startswith('computer_use_linux'): cul.append(n)
    if e.get('type')=='tool_execution_end' and e.get('toolName')=='desktop_script':
        if e.get('isError'): ds_err+=1
        else: ds_ok+=1
print('starts', dict(starts))
print('desktop_script end ok', ds_ok, 'err', ds_err)
print('non-host-run bash', len(bad_bash), bad_bash[:5])
print('computer_use_linux calls', len(cul), cul[:5])
