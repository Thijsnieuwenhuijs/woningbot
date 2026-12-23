import re, sys, collections
from urllib.parse import urljoin, urlsplit
from bs4 import BeautifulSoup
import bot
o = bot.Ophaler()
def toon(url, browser=False, detail=False, kaart=False):
    print("\n@@", url, "(browser)" if browser else "")
    try:
        o.controleer_robots(url)
        if browser: t = o.met_browser(url); eind = url
        else:
            r = o._get(url); t, eind = r.text, r.url; print("@ status", r.status_code, "->", eind)
            if r.status_code != 200: return
    except Exception as e:
        print("@ FOUT", type(e).__name__, str(e)[:230]); return
    s = BeautifulSoup(t, "lxml"); hs = [urljoin(eind, a["href"]) for a in s.find_all("a", href=True)]
    print("@ titel", (s.title.get_text() if s.title else "")[:80].strip(), "| links", len(hs), "| €", len(re.findall("€", s.get_text())))
    ws = bot.lees_woningen(t, eind, {"naam": "x"}); print("@ gelezen", len(ws), [w.titel[:40] for w in ws[:3]], [w.url for w in ws[:2]])
    if kaart:
        n = 0
        for x in s.find_all(string=re.compile("€")):
            p = x.parent
            for _ in range(12):
                if p.name in ("body","[document]") or p.find("a", href=True) or p.name == "a": break
                p = p.parent
            a = p if p.name == "a" else p.find("a", href=True)
            print("@K", p.name, re.sub(r"\s+"," ",p.get_text(" ",strip=True))[:170], "=>", (a.get("href") if a else None)); n += 1
            if n > 3: break
        for a in [h for h in hs if re.search(r"/page|page=|pagina|/p/", h, re.I)][:3]: print("@P", a)
    k = collections.OrderedDict((h, 1) for h in hs if re.search(r"huur|rent|aanbod|page|pagina|woning", h, re.I) and bot.zelfde_site(h, eind))
    for h in list(k)[:(40 if detail else 9)]: print("@  ", h[:150])
P = sys.argv[1:]
for l in open("diag.txt"):
    l = l.strip()
    if l: d = l.split(); toon(d[0], "b" in d[1:], "d" in d[1:], "k" in d[1:])

r=BeautifulSoup(o._get('https://www.rotsvast.nl/wonen/').text,'lxml')
print('@@ ROTS',[a['href'] for a in r.find_all('a',href=True)][70:123])
for x in r.find_all(string=re.compile(r"p\.?/?m|per maand|Amsterdam"))[:6]: print("@R", re.sub(r"\s+"," ",x.parent.parent.get_text(" ",strip=True))[:160])
B=[{"naam":"Het Stadshuis","url":"https://hetstadshuis.nl/te-huur/","plaats":"Amsterdam"},
 {"naam":"MvA","url":"https://www.makelaarsvan.amsterdam/aanbod/","link":r"/aanbod/am\d+/"},
 {"naam":"FK","url":"https://fransenkroes.nl/aanbod/","link":r"/woning/[^/]+/?$"},
 {"naam":"SH","url":"https://www.smitenheinen.nl/aanbod"},
 {"naam":"BC","url":"https://www.thebrokersclub.nl/aanbod","link":r"/aanbod/\d+/AM\d+$"}]
import tomllib
F=tomllib.loads(open("config.toml").read())["filters"]
for b in B:
    for h,n in ((o.gewoon,"gewoon"),(o.met_browser,"browser")):
        try:
            ws=bot.lees_woningen(h(b["url"]),b["url"],b); print("@W",b["naam"],n,len(ws),"past",sum(bot.past(w,F,b) for w in ws),[(w.titel[:30],w.prijs,w.m2,w.slaapkamers) for w in ws[:4]])
        except Exception as e: print("@W",b["naam"],n,type(e).__name__,str(e)[:80])
o.sluit()
