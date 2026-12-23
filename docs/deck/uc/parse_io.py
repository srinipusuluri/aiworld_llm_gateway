import os
ROOT=os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)),"..","..",".."))
import re,html,json
h=open(ROOT+"/apps/console/docs-src/use-case-io.html").read()
ucs=re.split(r'<details class="uc" id="(uc\d\d)"',h)[1:]
out={}
def tx(s): return html.unescape(re.sub(r'<[^>]+>','',s))
for i in range(0,len(ucs),2):
    uid=ucs[i].upper(); b=ucs[i+1]
    steps=[]
    for ex in re.split(r'<div class="ex">',b)[1:]:
        hd=tx(re.search(r'<div class="exh">(.*?)</div>',ex,re.S).group(1))
        m=re.match(r'Step (\d+) · (\S+) (.*?)\s+(\d{3})\s*$',hd.strip())
        codes=[tx(c) for c in re.findall(r'<pre><code>(.*?)</code></pre>',ex,re.S)]
        steps.append(dict(hd=hd.strip(),req=codes[0] if codes else "",res=codes[1] if len(codes)>1 else ""))
    out[uid]=steps
json.dump(out,open("io.json","w"))
print(len(out))
