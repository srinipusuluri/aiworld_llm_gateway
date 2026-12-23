import os
ROOT=os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)),"..","..",".."))
import json,re,html,sys
sys.path.insert(0,".")
from compact import *
from meta import M
doc=json.load(open("ucdoc.json")); io=json.load(open("io.json"))
tax=[]
for l in open(ROOT+"/docs/use-case-taxonomy.md"):
    m=re.match(r'\| (UC\d\d) \| (.*?) \| (.*?) \| (.*?) \| built \|',l)
    if m: tax.append(dict(id=m[1],type=m[2],sub=m[3],name=m[4].replace("`","")))
ORDER=["Core LLM Access","Cost & Capacity Control","Agents & Tools","Data Protection & Safety","Reliability & Resilience","Quality & Evaluation","Access & Governance","Observability & Operations","Data Governance","Configuration & Change Management"]
PROB={"Core LLM Access":"Apps should not care which vendor, model or protocol serves them. One front door, many models.",
"Cost & Capacity Control":"Without limits a loop or a spike burns money and starves other teams. Every ceiling here is enforced before the provider is called.",
"Agents & Tools":"Agents call tools and read documents. Both need authorization, approval, isolation and a defense against hostile content.",
"Data Protection & Safety":"Prompts and answers can carry personal data, attacks or malformed output. The gateway checks both directions.",
"Reliability & Resilience":"Providers fail and slow down. Callers should not notice, and operators should be able to recover.",
"Quality & Evaluation":"A model or prompt change you cannot measure is a change you cannot gate. Evals run through the same gateway.",
"Access & Governance":"Who may call what, as which tenant, with whose credentials.",
"Observability & Operations":"Every call must be traceable, measurable and alertable, with one error shape.",
"Data Governance":"Stored data needs retention limits, erasure rights and regional control.",
"Configuration & Change Management":"Policy changes need history, review and a safe way to roll out and back."}
def cons(u):
    r=doc[u]["run"]; c=r.split("Console:",1)[1] if "Console:" in r else ""
    c=re.sub(r'\*\*Expected.*','',c).replace("*","").strip().rstrip(".")
    if c.lower().startswith("n/a"): c="no console page (checked at the OTLP collector)"
    return c
def checks(u):
    if u=="UC60":
        s=json.load(open(ROOT+"/docs/samples/UC60.json"))["scenario"]["checks"]
        return [f'ok  {c["label"]}' + (f' -> {c["actual"]}' if c.get("actual") and len(c["actual"])<14 else "") for c in s]
    h=open(ROOT+"/apps/console/docs-src/use-case-io.html").read()
    i=h.find('id="uc20"'); j=h.find('</details>',i)
    rows=re.findall(r'<tr><td[^>]*>(.*?)</td><td[^>]*>(.*?)</td><td[^>]*>(.*?)</td></tr>',h[i:j],re.S)
    out=[]
    for a,b,c in rows:
        t=lambda x:html.unescape(re.sub(r'<[^>]+>','',x)).strip()
        out.append(f"{t(a)}  {t(b)}"+(f" -> {t(c)}" if t(c) and len(t(c))<14 else ""))
    return out
import textwrap
def wrap(lines,w=58):
    o=[]
    for l in lines:
        o+=textwrap.wrap(l,w,subsequent_indent="     ")
    return o
out=[]
for t in ORDER:
    out.append(dict(kind="divider",type=t,problem=PROB[t],ucs=[x for x in tax if x["type"]==t]))
ucs=[]
for x in tax:
    u=x["id"]; what,knobs,gotcha,chain,hl=M[u]
    if u in PICK:
        st=io[u][PICK[u]-1]; label=re.sub(r'^Step \d+ · ','',st["hd"]); label=re.sub(r'(\S+ \S+)/…',r'\1/…',label)
        req=parse_req(st["req"],5); res=parse_res(st["res"],8); kind="captured"
        label=re.sub(r' (\d{3})$',r' → \1',label)
    else:
        ck=wrap(checks(u)); req=ck[:5]; res=ck[5:13]; kind="checks"; label="scenario checks (no plain HTTP pair captured)"
        if u=="UC20": req=wrap(checks(u))[:4]; res=wrap(checks(u))[4:12]
    exp=re.sub(r'\*\*','',doc[u]["exp"]).strip()
    exp=exp.split(". ")[0].rstrip(".")
    notes=(f"{what} Scenario check: {exp}. "
           f"In the console look at {cons(u)}. "
           f"Watch out: {gotcha} Run it yourself with: python demo/run_usecases.py --only {u}.")
    ucs.append(dict(id=u,type=x["type"],sub=x["sub"],name=x["name"],what=what,knobs=knobs,gotcha=gotcha,chain=chain,hl=hl,req=req,res=res,kind=kind,label=label,console=cons(u),notes=notes))
byid={u["id"]:u for u in ucs}
json.dump(dict(order=ORDER,dividers=out,ucs=[byid[x["id"]] for x in tax],prob=PROB),open("uc_data.json","w"),indent=1,ensure_ascii=False)
print(len(ucs))
