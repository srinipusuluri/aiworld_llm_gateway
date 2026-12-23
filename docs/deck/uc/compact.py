import json,re
W=58
PICK={"UC01":2,"UC13":1,"UC02":1,"UC22":3,"UC23":3,"UC24":3,"UC25":1,"UC26":1,"UC27":1,"UC28":2,"UC36":2,"UC57":1,"UC14":2,"UC21":1,"UC29":4,"UC30":3,"UC31":3,"UC32":3,"UC33":1,"UC15":2,"UC03":1,"UC04":3,"UC05":3,"UC34":1,"UC18":2,"UC53":2,"UC06":2,"UC35":1,"UC07":1,"UC54":3,"UC69":2,"UC70":1,"UC08":3,"UC12":3,"UC37":4,"UC38":5,"UC39":3,"UC40":4,"UC41":4,"UC42":4,"UC43":5,"UC44":4,"UC45":6,"UC16":3,"UC66":3,"UC64":3,"UC65":4,"UC09":4,"UC10":3,"UC11":5,"UC55":3,"UC56":1,"UC17":2,"UC46":2,"UC19":1,"UC67":4,"UC68":6,"UC47":2,"UC48":5,"UC49":3,"UC50":2,"UC51":2,"UC52":2,"UC58":4,"UC59":2,"UC61":4,"UC62":6,"UC63":3}
NOISE={"id","object","created","system_fingerprint","request_id"}
def cut(s,w=W):
    s=re.sub(r"\s+"," ",s)
    return s if len(s)<=w else s[:w-1]+"…"
def cj(v): return json.dumps(v,separators=(", ",": "),ensure_ascii=False)
def kv(d,maxlines,skip=()):
    L=[]
    for k,v in d.items():
        if k in skip: continue
        L.append(cut(f'"{k}": {cj(v)}'))
    if len(L)>maxlines: L=L[:maxlines-1]+["…"]
    return L
def parse_req(req,maxlines=6):
    m=re.match(r'curl -s -X (\w+) "\$GW(\S*)"',req)
    method,path=(m.group(1),m.group(2)) if m else ("?","?")
    path=re.sub(r'\?.*',lambda x:x.group(0),path)
    body=None
    mb=re.search(r"-d '(.*)'\s*$",req,re.S)
    if mb:
        try: body=json.loads(mb.group(1))
        except Exception:
            body=None
            mm=re.search(r'"model": "([^"]+)"',mb.group(1)); mc=re.search(r'"content": "(.{0,40})',mb.group(1))
            extra=[]
            if mm: extra.append(f'"model": "{mm.group(1)}"')
            if mc: extra.append(cut('user: '+mc.group(1)+'… (long prompt, abridged)'))
            return [cut(f"{method} {path}")]+extra
    first=cut(f"{method} {path}")
    lines=[first]
    if isinstance(body,dict):
        if "messages" in body:
            msgs=body.pop("messages")
            for x in msgs[-2:]:
                c=x.get("content"); c=c if isinstance(c,str) else cj(c)
                lines.append(cut(f'{x.get("role")}: {c}'))
            if len(msgs)>2: lines.append(f"(+{len(msgs)-2} earlier messages)")
        lines+=kv(body,maxlines-1)
    elif body is not None: lines.append(cut(cj(body)))
    return lines[:maxlines]
def parse_res(res,maxlines=8):
    parts=res.split("\n\n",1)
    head=parts[0].split("\n"); body=parts[1] if len(parts)>1 else ""
    lines=[head[0]]
    hs=[x for x in head[1:] if not x.startswith("x-request-id") and not x.startswith("content-") and not x.startswith("x-limit-calls-tenant") and not x.startswith("x-limit-tokens") and not x.startswith("x-limit-spend")]
    pri=[x for x in hs if re.match(r'(retry-after|x-gateway-(cache|provider|model|route|fallback)|x-ratelimit-(limit|remaining)|x-limit-(code|warning|scope|window|limit)|x-client|www-auth)',x)]
    for x in (pri or hs)[:3]: lines.append(cut(x))
    body=body.strip()
    if body.startswith("{") or body.startswith("["):
        try: o=json.loads(body)
        except Exception:
            flat=re.sub(r"\s+"," ",body).replace("{ ","{").replace("[ ","[")
            import textwrap
            wl=textwrap.wrap(flat,W,break_long_words=True)
            lines+=wl[:maxlines-len(lines)-1]
            lines.append("…"); return lines[:maxlines]
        if isinstance(o,dict) and "choices" in o and o["choices"]:
            c=o["choices"][0]; msg=c.get("message") or {}
            lines.append(cut(f'"model": "{o.get("model")}"'))
            cnt=msg.get("content"); 
            if msg.get("tool_calls"): lines.append(cut('"tool_calls": '+cj([ {"name":t.get("function",{}).get("name")} for t in msg["tool_calls"]])))
            lines.append(cut(f'"content": {cj(cnt)}'))
            lines.append(cut(f'"finish_reason": "{c.get("finish_reason")}"'))
            if o.get("usage"): lines.append(cut('"usage": '+cj(o["usage"])))
            g=o.get("gateway")
            if g: lines.append(cut('"gateway": '+cj({k:v for k,v in g.items() if v not in (None,[],{},False,0)})))
        elif isinstance(o,dict):
            lines+=kv(o,maxlines-len(lines),NOISE)
        else:
            lines.append(cut(cj(o)))
    elif body:
        bl=[x for x in body.split("\n") if x.strip()]
        for x in bl[:maxlines-len(lines)-1]: lines.append(cut(x))
        if len(bl)>maxlines-len(lines): lines.append("…")
    return lines[:maxlines]
if __name__=="__main__":
    d=json.load(open("io.json"))
    for u in sorted(PICK):
        s=d[u][PICK[u]-1]
        print("=====",u,s['hd']); print("\n".join(parse_req(s['req']))); print("--"); print("\n".join(parse_res(s['res'])))
