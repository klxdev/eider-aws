"""Write live/lists programs: one read-only list call per service, for a check against AWS.

    python3 scripts/live-lists.py <eider-aws checkout> <output dir>

For each generated module it takes the shortest list_* operation whose input has no required
member; Cost Explorer is left out because its requests are billed. It writes batchNN.ei (25
services each; copy them into the checkout to build them) and listNN, the services in that
batch. Run one service per process, with AWS_PROFILE and AWS_REGION set: `./batchNN sqs`
prints `sqs list_queues OK`, or `ERR` and the error.
"""
import re,glob,os,sys
root,out=sys.argv[1],sys.argv[2]
os.makedirs(out,exist_ok=True)
skip={'costexplorer'}
picks=[];none=[]
hdr=re.compile(r'; \d+ operations\)')
for f in sorted(glob.glob(root+'/*.ei')):
    m=os.path.basename(f)[:-3]; t=open(f).read()
    if not hdr.search(t[:600]) or m in skip: continue
    zero=dict(re.findall(r'^pub fn (new_\w+)\(\) -> (\w+) ',t,re.M))
    bytype={v:k for k,v in zero.items()}
    c=[(n,ty) for n,ty in re.findall(r'^pub fn (list_\w+)\(c: Client, input: (\w+)\)',t,re.M) if not n.endswith('_pages') and ty in bytype]
    if not c: none.append(m); continue
    n,ty=min(c,key=lambda x:(len(x[0]),x[0]))
    picks.append((m,n,bytype[ty]))
B=25
for b in range(0,len(picks),B):
    grp=picks[b:b+B]; k=b//B
    s=['import core.sys','import std.bytes','import std.env','import aws.client']+[f'import aws.{m}' for m,_,_ in grp]+['']
    for m,n,z in grp:
        s+=[f'fn call_{m}() uses net, io, clock, threads, fs {{',
            '    let cfg = match client.load() {',
            '        Ok(c) => c',
            '        Err(e) => { print("config: {e}"); return }',
            '    }',
            f'    let c = match {m}.new(cfg) {{',
            f'        Ok(c) => c',
            f'        Err(e) => {{ print("{m} {n} NEW {{e}}"); return }}',
            f'    }}',
            f'    match {m}.{n}(c, {m}.{z}()) {{',
            f'        Ok(_) => print("{m} {n} OK"),',
            f'        Err(e) => {{',
            f'            let t = client.error_text(e)',
            f'            print("{m} {n} ERR {{t}}")',
            f'        }}',
            f'    }}',
            '    // exit before the client is dropped: dropping one that spoke HTTP/2 hangs',
            '    env.exit(0)',
            f'}}','']
    s+=['fn main() uses net, io, clock, threads, fs {','    for x in env.args() {']+[f'        if bytes.eq(x.copy(), sys.lit("{m}")) {{ call_{m}() }}' for m,_,_ in grp]+['    }','}','']
    open(f'{out}/list{k:02d}','w').write('\n'.join(m for m,_,_ in grp)+'\n')
    open(f'{out}/batch{k:02d}.ei','w').write('\n'.join(s))
print(len(picks),'picked;',len(none),'without a no-argument list operation:',' '.join(none))
