import json, sys, threading
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
import bot

F = {"min_huur": 500, "max_huur": 2500, "min_m2": 50, "min_slaapkamers": 2, "plaatsen": ["Amsterdam"],
     "uitsluiten": ["65+", "parkeerplaats"], "voorkeur_postcodes": [1018]}


@pytest.mark.parametrize("t,v", [
    ("€ 2.450,- per maand", 2450), ("€2,400 excl.", 2400), ("€1250,-/mnd", 1250), ("€ 1620,-per maand", 1620),
    ("€ 1.850 per maand", 1850), ("€ 2.295,00 p.m.", 2295), ("€ 2 450 p/m", 2450), ("€ 2.565,- p/m", 2565),
    ("€ 575.000,- k.k.", None), ("Prijs op aanvraag", None), ("€ 22 servicekosten, huur € 2.500", 2500),
    ("€ 1.200.000,-", None), ("€ 2.180 87 m²", 2180), ("€ 2180 87 m²", 2180), ("€ 950 100 m²", 950)])
def test_prijs(t, v): assert bot.lees_prijs(t) == v


@pytest.mark.parametrize("t,v", [
    ("58 m² slaapkamer(s) 2 Appartement", 2), ("58 m2 slaapkamer(s) 3", 3), ("2 slaapkamers 68 m²", 2),
    ("Slaapkamers: 3", 3), ("3 kamers", 2), ("Kamers: 3 Woonoppervlak: 90 m²", 2), ("2 kamer(s)", 1), ("90 m²", None), ("2 bedrooms", 2)])
def test_slaapkamers(t, v): assert bot.lees_slaapkamers(t) == v


@pytest.mark.parametrize("t,v", [
    ("Verhuurd onder voorbehoud", True), ("Gereserveerd", True), ("Rented under condition", True), ("Verhuurd", True),
    ("Deze woning wordt verhuurd door", False), ("Beschikbaar", False), ("Verhuurder: MVGM", False)])
def test_weg(t, v): assert bot.is_weg(t) is v


@pytest.mark.parametrize("t,ja,nee", [
    ("Woningdelen Woonoppervlakte 87 m²", True, False), ("Woningdelers niet toegestaan", False, True),
    ("woningdelen is niet toegestaan", False, True), ("Geen woningdelers", False, True), ("sharing not allowed", False, True),
    ("Geschikt voor woningdelers", True, False), ("maximaal 1 persoon", False, True), ("maximaal 2 personen", False, False)])
def test_delen(t, ja, nee):
    assert bool(bot.DELEN_JA.search(t)) is ja and bool(bot.DELEN_NEE.search(t)) is nee


def test_delen_in_menu_telt_niet():
    s = bot.DELEN_JA_STRENG
    assert not s.search("Huren op maat Woningdelen Senioren") and s.search("Geschikt voor Woningdelen")
    assert s.search("woningdelers toegestaan")


def test_filters_in_config():
    import tomllib
    f = tomllib.loads((bot.MAP / "config.toml").read_text())["filters"]
    def w(t, **k): return bot.Woning("https://x.nl/w", "x", "Straat 1", "Amsterdam " + t, **{"prijs": 1500, **k})
    assert bot.past(w("Geen woningdelers", m2=45, slaapkamers=2), f, {}) and bot.past(w("Alleen studenten"), f, {})
    assert not bot.past(w("", slaapkamers=1), f, {}) and bot.past(w("", slaapkamers=None), f, {})
    assert not bot.past(w("", prijs=2600), f, {}) and not bot.past(w("65+"), f, {}) and not bot.past(w("Gereserveerd"), f, {})
    assert bot.kenmerken(w("", slaapkamers=0)) == "€1.500 · studio"


def test_robots():
    r = bot.Robots("User-agent: *\nDisallow: /*?page=\nAllow: /aanbod\nDisallow: /prive/\nDisallow: /x$\n\nUser-agent: GPTBot\nDisallow: /")
    assert r.mag("https://a.nl/aanbod") and r.mag("https://a.nl/xy") and r.mag("https://a.nl/")
    assert not r.mag("https://a.nl/x") and not r.mag("https://a.nl/prive/1") and not r.mag("https://a.nl/lijst?page=2")
    assert not bot.Robots("User-agent: Woningbot\nDisallow: /").mag("https://a.nl/")
    assert bot.Robots("").mag("https://a.nl/")


VESTEDA = """<ul><li><div><a href="/nl/huurwoningen-amsterdam/de-enter/joan-muyskenweg-4e1-amsterdam-39157"><article>
<header><h3>Joan Muyskenweg 4E1</h3><div>€ 2180,-per maand</div><div>Amsterdam</div></header><span>Woningdelen</span>
<ul><li>Woonoppervlakte 87 m²</li><li>slaapkamer(s) 2</li></ul></article></a><button>Favoriet</button></div></li>
<li><a href="/nl/huurwoningen-amsterdam/singelblok/elzenhagensingel-1135-amsterdam-188704"><article><span>Gereserveerd</span>
<h3>Elzenhagensingel 1135</h3><div>€ 1620,-per maand</div><ul><li>58 m²</li><li>slaapkamer(s) 2</li></ul></article></a></li>
<li><a href="/nl/huurwoningen-duivendrecht/clarissenhof/clarissenhof-45-duivendrecht-11190"><h3>Clarissenhof 45</h3>
€ 1885,-per maand Duivendrecht 114 m² slaapkamer(s) 4</a></li></ul>"""


def test_vesteda():
    b = {"naam": "V", "link": r"/huurwoningen-[^/]+/[^/]+/[^/]+-\d+$"}
    ws = bot.lees_woningen(VESTEDA, "https://www.vesteda.com/nl/woning-zoeken?s=Amsterdam", b)
    assert [(w.titel, w.prijs, w.m2, w.slaapkamers) for w in ws] == [
        ("Joan Muyskenweg 4E1", 2180, 87, 2), ("Elzenhagensingel 1135", 1620, 58, 2), ("Clarissenhof 45", 1885, 114, 4)]
    assert [bot.past(w, F, b) for w in ws] == [True, False, False]
    bot.geef_opmerkingen(ws[0], F, b)
    assert ws[0].opmerkingen == ["✅ Woningdelen staat in de advertentie", "❔ Niet gevonden: buurt"]


def test_losse_links_zonder_patroon():
    """Kaart met aparte foto-, titel- en knoplink; prijs buiten de links."""
    h = "".join(f"""<div class=c><a href="/huur/keizersgracht-{n}-1?utm_source=x"><img></a><div><h4><a href="/huur/keizersgracht-{n}-1">Keizersgracht {n}-1</a></h4>
      <p>1015 CJ Amsterdam</p></div><p>€ 2.{n},- p/m</p><p>75 m^2</p><a href="/huur/keizersgracht-{n}-1#x">Bekijk</a></div>""" for n in (100, 200))
    ws = bot.lees_woningen(f"<nav><a href='/a-b-c'>€ 999</a></nav><main>{h}</main>", "https://x.nl/huur", {"naam": "x"})
    assert [(w.url, w.titel, w.prijs, w.m2, w.postcode) for w in ws] == [
        ("https://x.nl/huur/keizersgracht-100-1", "Keizersgracht 100-1", 2100, 75, 1015),
        ("https://x.nl/huur/keizersgracht-200-1", "Keizersgracht 200-1", 2200, 75, 1015)]


def test_amsterdamseweg_is_niet_amsterdam():
    w = bot.Woning("https://x.nl/woning/arnhem-amsterdamseweg-5", "x", "Amsterdamseweg 5", "Amsterdamseweg 5 Arnhem € 1.500 90 m²", 1500, 90)
    assert not bot.past(w, F, {})


def test_titel_uit_adres():
    h = '<div><a href="/appartement-te-huur/amsterdam/leidsekruisstraat/11119686.html"><h3>Amsterdam</h3> € 2.150 72 m 2</a></div>'
    w, = bot.lees_woningen(h, "https://k.nl/", {"naam": "k", "link": "-te-huur/"})
    assert (w.titel, w.m2) == ("Leidsekruisstraat", 72)
    b = {"naam": "1", "link": "/huur/", "slug_weg": r"-\d+-\d+$"}
    w, = bot.lees_woningen('<a href="/huur/amsterdam/flat/nida+senffstraat-3645-14">€ 2.350 80㎡</a>', "https://k.nl/", b)
    assert (w.titel, w.m2) == ("Nida Senffstraat", 80)


def test_objectnummer_uit_titel():
    h = '<div><h3><a href="/huren/gerard-doustraat-amsterdam-h102601318/">Gerard Doustraat Amsterdam H102601318</a></h3> € 2.400 70 m²</div>'
    w, = bot.lees_woningen(h, "https://r.nl/huren/", {"naam": "r", "link": r"/huren/[^/]+-h\d+/?$"})
    assert w.titel == "Gerard Doustraat"


def test_mail():
    m = EmailMessage(); m["From"] = "alerts@pararius.nl"; m.set_content("x")
    m.add_alternative("""<table><tr><td><a href="https://click.x.com/abc"><h3>Appartement Overtoom 12</h3></a> 1054 HJ Amsterdam € 2.300 p.m. 70 m² 3 kamers</td></tr>
      <tr><td><a href="https://click.x.com/uit">Afmelden</a></td></tr></table>""", subtype="html")
    w, = bot.woningen_uit_mail(m.as_bytes(), "pararius.nl")
    assert (w.titel, w.prijs, w.m2, w.slaapkamers) == ("Appartement Overtoom 12", 2300, 70, 2) and bot.past(w, F, {})


# ---- hele rondes tegen een nagebootste site en Telegram ----

@pytest.fixture
def wereld(tmp_path, monkeypatch):
    w = {"paginas": {}, "robots": "", "berichten": [], "telegram_ok": True, "agents": set(), "straten": {}, "opgezocht": []}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def uit(self, code, tekst, soort="text/html; charset=utf-8"):
            self.send_response(code); self.send_header("content-type", soort); self.end_headers(); self.wfile.write(tekst.encode())
        def do_GET(self):
            w["agents"].add(self.headers["user-agent"])
            if self.path.startswith("/pdok"):
                w["opgezocht"].append(self.path)
                doc = next(([{"straatnaam": "Andere straat", "postcode": "1012AB"}, {"straatnaam": s}, {"straatnaam": s, "postcode": p}] for s, p in w["straten"].items() if s.split()[-1].lower().replace('á', 'a') in self.path.lower()), [])
                return self.uit(200, json.dumps({"response": {"docs": doc}}), "application/json")
            if self.path == "/robots.txt": return self.uit(200, w["robots"], "text/plain")
            self.uit(*w["paginas"].get(self.path, (404, "")))
        def do_POST(self):
            d = json.loads(self.rfile.read(int(self.headers["content-length"])))
            if self.path.endswith("getUpdates"):
                return self.uit(200, json.dumps({"ok": True, "result": [{"message": {"chat": {"id": -5}}}]}))
            if not w["telegram_ok"]: return self.uit(400, '{"ok":false,"description":"chat not found"}')
            w["berichten"].append(d); self.uit(200, '{"ok":true}')

    s = ThreadingHTTPServer(("127.0.0.1", 0), H); threading.Thread(target=s.serve_forever, daemon=True).start()
    w["url"] = f"http://127.0.0.1:{s.server_port}"
    monkeypatch.setattr(bot, "PDOK", w["url"] + "/pdok"); monkeypatch.setattr(bot, "TELEGRAM", w["url"]); monkeypatch.setattr(bot, "STAAT", tmp_path / "d" / "staat.json")
    monkeypatch.setattr(bot.time, "sleep", lambda s: None)
    w["uur"], w["dag"] = 12, 24
    monkeypatch.setattr(bot, "nu_nl", lambda: bot.dt.datetime(2026, 12, w["dag"], w["uur"], 2))
    for k, v in {"TELEGRAM_TOKEN": "GEHEIM", "TELEGRAM_CHAT_ID": "-5", "no_proxy": "127.0.0.1", "NO_PROXY": "127.0.0.1"}.items(): monkeypatch.setenv(k, v)
    monkeypatch.delenv("MAIL_GEBRUIKER", raising=False)
    yield w
    s.shutdown()


def kaart(n, prijs=2000, extra=""):
    return f'<li><a href="/w/straat-{n}"><h3>Prinsenstraat{"abcdefghijklmnopqrstuvwxyz"[n % 26]} {n}</h3></a> Amsterdam € {prijs} 80 m² 3 kamers {extra}</li>'

CFG = {"filters": F, "mail": {"afzenders": []}}
def bron(w, naam="A", pad="/a"): return {"naam": naam, "url": w["url"] + pad, "link": r"/w/"}


def test_rondes(wereld):
    w, b = wereld, [bron(wereld)]
    w["paginas"]["/a"] = (200, kaart(1) + kaart(2) + kaart(3, 3000))
    assert bot.ronde(CFG, b, False) == 0
    assert len(w["berichten"]) == 1 and "2 woningen die nu al" in w["berichten"][0]["text"]      # startoverzicht
    bot.ronde(CFG, b, False); assert len(w["berichten"]) == 1                                      # niets dubbel
    w["paginas"]["/a"] = (200, kaart(4) + kaart(1) + kaart(2) + kaart(3, 2400))
    bot.ronde(CFG, b, False)
    assert len(w["berichten"]) == 2 and "2 nieuwe woningen" in w["berichten"][1]["text"]           # nieuw + in prijs verlaagd, samen
    w["paginas"]["/a"] = (200, kaart(5) + kaart(4)); bot.ronde(CFG, b, False)
    assert w["berichten"][2]["reply_markup"]["inline_keyboard"][0][0]["url"].endswith("/w/straat-5")  # één woning: met knop
    assert w["agents"] == {bot.AGENT}


def test_advertentie_zelf_telt_mee(wereld):
    w, b = wereld, [bron(wereld)]
    w["paginas"]["/a"] = (200, kaart(1)); bot.ronde(CFG, b, False); w["berichten"].clear()
    w["paginas"]["/a"] = (200, kaart(1) + kaart(2) + kaart(3))
    w["paginas"]["/w/straat-2"] = (200, "<h1>Prinsenstraat</h1><p>Woningdelers zijn niet toegestaan</p>")
    w["paginas"]["/w/straat-3"] = (200, "<h1>Prinsenstraat</h1><p>1018 AB. Geschikt voor woningdelers</p>")
    bot.ronde(CFG, b, False)
    t, = [m["text"] for m in w["berichten"]]
    assert "🚫 delen" in t and "✅ delen" in t      # opmerking, geen filter


def test_startoverzicht_zoekt_onbekende_slaapkamers_op(wereld):
    w = wereld
    k = lambda n: f'<li><a href="/w/straat-{n}"><h3>Prinsenstraat {n}</h3></a> Amsterdam € {2000 + n} 80 m²</li>'
    w["paginas"] = {"/a": (200, k(1) + k(2) + k(3)), "/w/straat-1": (200, "<h1>x</h1> 1 slaapkamer"), "/w/straat-2": (200, "<h1>x</h1> 2 slaapkamers")}
    bot.ronde(CFG, [bron(w)], False)
    assert "2 woningen die nu al" in w["berichten"][0]["text"] and "straat-1" not in w["berichten"][0]["text"]


def test_noord_valt_af(wereld):
    w = wereld; f = {**F, "niet_postcodes": [[1020, 1039]], "niet_buurten": ["Overhoeks"]}; cfg = {**CFG, "filters": f}
    k = lambda n, t, x="": f'<li><a href="/w/s-{n}"><h3>{t}</h3></a> Amsterdam € {2000 + n} 80 m² 2 slaapkamers {x}</li>'
    w["straten"] = {"tt. Vásumweg": "1033SG", "Overtoom": "1054HJ", "Maasstraat": "1078HA"}
    w["paginas"]["/a"] = (200, k(1, "Appartement Tt. Vasumweg 32 R3") + k(2, "Overtoom 12") + k(3, "Onbekendelaan 5", "Overhoeks")
                          + k(4, "Grasweg 3", "1031 HW") + k(5, "Kadeplein 9", "1019 AB") + k(6, "Maasstraat 29D") + k(7, "Raadselpad 1"))
    bot.ronde(cfg, [bron(w)], False)
    t = w["berichten"][0]["text"]
    assert "4 woningen die nu al" in t and all(x in t for x in ("Overtoom", "Kadeplein", "Maasstraat", "Raadselpad"))
    n = len(w["opgezocht"]); bot.ronde(cfg, [bron(w)], False)
    assert len(w["opgezocht"]) == n and len(w["berichten"]) == 1        # antwoorden worden onthouden


@pytest.mark.parametrize("t,v", [("Appartement Tt. Vasumweg 32 R3", "Tt. Vasumweg"), ("Amsterdam Grasweg 128", "Grasweg"),
    ("Eerste Helmersstraat 86 R", "Eerste Helmersstraat"), ("Van Leijenberghlaan 262 – Amsterdam", "Van Leijenberghlaan"),
    ("Jan van Zutphenstraat 261, Amsterdam", "Jan van Zutphenstraat"), ("Amsterdamseweg 5", "Amsterdamseweg"), ("Nida Senffstraat", "Nida Senffstraat")])
def test_straat(t, v): assert bot.straat_van(t) == v


def test_alles_stuurt_opnieuw_en_onthoudt(wereld):
    w = wereld; b = [bron(w), bron(w, "B", "/b")]
    w["paginas"] = {"/a": (200, kaart(1) + kaart(2)), "/b": (200, kaart(7))}; bot.ronde(CFG, b, False); w["berichten"].clear()
    w["paginas"]["/b"] = (500, "")
    bot.ronde(CFG, b, False, alles=True)
    assert len(w["berichten"]) == 1 and "2 woningen die nu al" in w["berichten"][0]["text"]
    w["paginas"]["/b"] = (200, kaart(7)); w["berichten"].clear()
    bot.ronde(CFG, b, False); assert not w["berichten"]      # ook de haperende bron blijft onthouden


def test_dagoverzicht(wereld):
    w, b = wereld, [bron(wereld)]
    w["paginas"]["/a"] = (200, kaart(1)); bot.ronde(CFG, b, False); w["berichten"].clear()
    w["uur"] = 18; bot.ronde(CFG, b, False); assert not w["berichten"]
    w["uur"] = 19; bot.ronde(CFG, b, False); bot.ronde(CFG, b, False)
    m, = w["berichten"]                                                    # één keer, ook na een extra ronde
    assert "geen nieuwe woningen" in m["text"] and "3 keer gekeken, 1 van de 1 sites" in m["text"] and m["disable_notification"]
    w["berichten"].clear(); w["dag"], w["uur"] = 25, 9
    w["paginas"]["/a"] = (200, kaart(1) + kaart(2)); bot.ronde(CFG, b, False)
    w["uur"] = 19; bot.ronde(CFG, b, False)
    assert len(w["berichten"]) == 2 and "Vandaag 1 nieuwe woning gevonden" in w["berichten"][1]["text"]


def test_catalogus(wereld):
    import csv
    w, b = wereld, [bron(wereld)]
    lees = lambda: list(csv.DictReader(bot.STAAT.with_name("catalogus.csv").open(encoding="utf-8")))
    w["paginas"]["/a"] = (200, kaart(1) + kaart(2)); bot.ronde(CFG, b, False)
    assert [r["Woning"] for r in lees()] == ["Prinsenstraatb 1", "Prinsenstraatc 2"] and lees()[0]["Huur"] == "2000"
    # verdwenen en opnieuw geplaatst onder een andere link: geen nieuw bericht
    w["berichten"].clear(); w["paginas"]["/a"] = (200, kaart(2)); bot.ronde(CFG, b, False)
    w["paginas"]["/a"] = (200, kaart(2) + kaart(1).replace("/w/straat-1", "/w/opnieuw-99")); bot.ronde(CFG, b, False)
    assert not w["berichten"]
    # andere woning in dezelfde straat voor dezelfde prijs: wel een bericht
    w["paginas"]["/a"] = (200, kaart(2) + kaart(1).replace("/w/straat-1", "/w/x-5").replace("Prinsenstraatb 1", "Prinsenstraatb 5")); bot.ronde(CFG, b, False)
    assert len(w["berichten"]) == 1 and len(lees()) == 4


def test_afgevallen_blijft_weg_en_niet_in_catalogus(wereld):
    w, b = wereld, [bron(wereld)]; k = '<li><a href="/w/s-8"><h3>Lange Straatnaam 8</h3></a> Amsterdam € 2000 80 m²</li>'
    w["paginas"]["/a"] = (200, kaart(1)); bot.ronde(CFG, b, False); w["berichten"].clear()
    w["paginas"] |= {"/a": (200, kaart(1) + k), "/w/s-8": (200, "<h1>x</h1> 1 slaapkamer")}
    bot.ronde(CFG, b, False); bot.ronde(CFG, b, False)
    assert not w["berichten"] and "Lange" not in bot.STAAT.with_name("catalogus.csv").read_text()


def test_telegram_storing_verliest_niets(wereld):
    w, b = wereld, [bron(wereld)]
    w["paginas"]["/a"] = (200, kaart(1)); bot.ronde(CFG, b, False)
    w["paginas"]["/a"] = (200, kaart(1) + kaart(2)); w["telegram_ok"] = False
    assert bot.ronde(CFG, b, False) == 1
    w["telegram_ok"] = True; w["berichten"].clear()
    assert bot.ronde(CFG, b, False) == 0 and len(w["berichten"]) == 1


def test_zelfde_woning_op_twee_sites(wereld):
    w = wereld; b = [bron(w), {**bron(w, "B", "/b"), "link": "/z/"}]
    w["paginas"]["/a"] = (200, kaart(1)); w["paginas"]["/b"] = (200, kaart(2).replace("/w/", "/z/")); bot.ronde(CFG, b, False); w["berichten"].clear()
    w["paginas"]["/a"] = (200, kaart(1) + kaart(9)); w["paginas"]["/b"] = (200, kaart(9).replace("/w/", "/z/"))
    bot.ronde(CFG, b, False); assert len(w["berichten"]) == 1


def test_weigering_wordt_gerespecteerd(wereld, capsys):
    w = wereld; w["paginas"]["/a"] = (403, ""); w["paginas"]["/b"] = (200, kaart(1))
    b = [bron(w), bron(w, "B", "/b")]
    assert bot.ronde(CFG, b, False) == 0 and len(w["berichten"]) == 1
    w["paginas"]["/a"] = (200, kaart(5)); bot.ronde(CFG, b, False)
    assert len(w["berichten"]) == 1 and "gepauzeerd" in capsys.readouterr().out
    w["robots"] = "User-agent: *\nDisallow: /b"
    bot.ronde(CFG, b, False); assert "robots.txt staat dit niet toe" in capsys.readouterr().out


def test_veel_nieuw_wordt_gebundeld(wereld):
    w, b = wereld, [bron(wereld)]
    w["paginas"]["/a"] = (200, kaart(1)); bot.ronde(CFG, b, False); w["berichten"].clear()
    w["paginas"]["/a"] = (200, "".join(kaart(n) for n in range(1, 25))); bot.ronde(CFG, b, False)
    assert len(w["berichten"]) == 1 and "23 nieuwe woningen" in w["berichten"][0]["text"]


def test_javascript_site_wordt_vanzelf_herkend(wereld):
    w, b = wereld, [bron(wereld)]
    w["paginas"]["/a"] = (200, f"<ul id=l></ul><script>setTimeout(()=>l.innerHTML={json.dumps(kaart(1))},300)</script>")
    bot.ronde(CFG, b, False)
    assert len(w["berichten"]) == 1 and json.loads(bot.STAAT.read_text())["bronnen"]["A"]["browser"] is True


def test_geheim_lekt_niet(wereld, monkeypatch, capsys):
    monkeypatch.setattr(bot, "TELEGRAM", "http://127.0.0.1:1")
    wereld["paginas"]["/a"] = (200, kaart(1)); assert bot.ronde(CFG, [bron(wereld)], False) == 1
    uit = capsys.readouterr(); assert "GEHEIM" not in uit.out + uit.err


def test_zonder_instellingen_geen_foutmail(wereld, monkeypatch):
    monkeypatch.delenv("TELEGRAM_TOKEN")
    assert bot.ronde(CFG, [bron(wereld)], False) == 0 and not bot.STAAT.exists()


def test_chat_id_en_controle(wereld, tmp_path, monkeypatch):
    assert bot.Telegram(False).meld_chat_ids() == 1 and "-5" in wereld["berichten"][0]["text"]
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "s.md")); wereld["paginas"]["/a"] = (200, kaart(1))
    assert bot.controle(CFG, [bron(wereld)]) == 0 and "1 van 1 bronnen werken" in (tmp_path / "s.md").read_text()


def test_paginering(wereld, monkeypatch):
    b = {"url": "p1", "volgende": "p{n}", "max_pagina": 25}
    assert len(bot.paginas(b, True)) == 25
    gezien = set()
    for i in range(3):
        monkeypatch.setattr(bot.time, "time", lambda i=i: i * 3600); gezien |= set(bot.paginas(b, False))
    assert gezien == {f"p{n}" for n in range(1, 26)}


def test_bronnen_en_config_kloppen():
    import re, tomllib
    bs = tomllib.loads((bot.MAP / "bronnen.toml").read_text())["bron"]
    assert len({b["naam"] for b in bs}) == len(bs)
    for b in bs: assert b["url"].startswith("https://"); re.compile(b.get("link", ""))
    vb = {"123Wonen": "https://www.123wonen.nl/huur/amsterdam/flat+galerij-portiek/rokin-3642-14",
          "LIV Residential": "https://livresidential.nl/huurwoningen/amsterdam/amsterdam/marius-bauerstraat-30-c8-1062ar-amsterdam",
          "HouseHunting": "https://househunting.nl/woningaanbod/7bf24867-2d03-48d0-9c6e-d8bfc970c2f2-leusdenhof-amsterdam/",
          "vb&t": "https://vbtverhuurmakelaars.nl/woning/diemen-jan-sluijtershof-86",
          "MVGM (ikwilhuren.nu)": "https://ikwilhuren.nu/object/amsterdam-1018dh-54-c15-plantage-middenlaan-3ba5f147652da38699f85468947c078d/",
          "Amsterdam Housing": "https://www.amsterdamhousing.com/en/amsterdam/osdorper-ban/6b2a5e1eb3071b0007a1876b",
          "Expat Housing": "https://expathousing.com/available-properties/anna-blamansingel-1102sx-amsterdam-3346/",
          "Huurportaal": "https://huurportaal.nl/listings/appartement-te-huur-paa5f30",
          "MVA (Amsterdamse makelaars)": "https://mva.nl/huur/woningen/vrolikstraat-58-2",
          "Vesteda": "https://www.vesteda.com/nl/huurwoningen-amsterdam/de-europa/overhoeksparklaan-180-amsterdam-19930"}
    per = {b["naam"]: b for b in bs}
    for n, u in vb.items(): assert bot.is_detail(u, per[n]["url"], per[n]["link"]), n
