#!/usr/bin/env python3
"""Woningbot: checkt huursites en stuurt passende woningen naar jullie Telegram.

  python bot.py              één ronde (dit gebeurt automatisch op vaste tijden)
  python bot.py --controle   test alle bronnen en maakt een overzicht, stuurt geen woningen
  python bot.py --chat-id    laat de bot in Telegram antwoorden met jullie chat-ID
  python bot.py --chat-test  controleert waar de meldingen heen gaan (groep of privé)
  python bot.py --alles      stuurt alles wat nu past in één overzicht, ook wat al gemeld is
  python bot.py --droog      één ronde, maar print de woningen in plaats van ze te sturen

De bot houdt zich aan robots.txt, maakt zich bekend als bot en stopt 24 uur
met een site die hem weigert. Hij omzeilt geen blokkades.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import email
import email.policy
import html
import imaplib
import json
import os
import re
import sys
import time
import tomllib
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

MAP = Path(__file__).resolve().parent
STAAT = MAP / "data" / "staat.json"
LAATSTE_UUR = 19  # vanaf dit uur (Nederlandse tijd) volgt het dagoverzicht
CATALOGUS = "catalogus.csv"  # komt naast staat.json
AGENT = "Woningbot/1.0 (persoonlijke woningzoeker; checkt een paar keer per dag)"
TELEGRAM = os.environ.get("TELEGRAM_API", "https://api.telegram.org")
VANDAAG = dt.date.today().isoformat()


# ------------------------------------------------------------------ uitlezen

@dataclass
class Woning:
    url: str
    bron: str
    titel: str
    tekst: str
    prijs: int
    m2: int | None = None
    slaapkamers: int | None = None
    postcode: int | None = None
    opmerkingen: list[str] = field(default_factory=list)
    bronregels: dict = field(default_factory=dict)

    @property
    def vingerafdruk(self) -> str:
        """Straat + prijs, om dezelfde woning op twee sites te herkennen."""
        straat = re.split(r"\d|,|\(", self.titel)[0]
        straat = re.sub(r"[^a-z]", "", straat.lower().replace("amsterdam", ""))
        return f"{straat}|{self.prijs}" if len(straat) >= 5 else ""

    @property
    def adresafdruk(self) -> str:
        """Straat + huisnummer + prijs: dezelfde woning, ook als dezelfde site hem opnieuw plaatst."""
        adres = re.sub(r"[^a-z0-9]", "", SOORT.sub("", self.titel).lower().replace("amsterdam", ""))
        return f"={adres}|{self.prijs}" if re.search(r"[a-z]{5}.*\d", adres) else ""


def lees_getal(ruw: str) -> int | None:
    """'2.450,-' '2,450' '2450' '2.450,00' -> 2450"""
    ruw = re.sub(r"\s", "", ruw).strip(".,")
    ruw = re.sub(r"[.,]\d{2}$", "", ruw)
    cijfers = re.sub(r"[.,]", "", ruw)
    return int(cijfers) if cijfers.isdigit() else None


def lees_prijs(tekst: str) -> int | None:
    if re.search(r"\bk\.\s?k\.|kosten koper|\bv\.\s?o\.\s?n\.", tekst, re.I):
        return None  # koopwoning
    for m in re.finditer(r"(?:€|\bEUR\b)\s*(\d\s\d{3}\b|\d[\d.,]*)", tekst):
        prijs = lees_getal(m.group(1))
        if prijs and 300 <= prijs <= 15000:
            return prijs
    return None


def lees_m2(tekst: str) -> int | None:
    for m in re.finditer(r"(\d{2,3})(?:[.,]\d+)?\s*(?:m²|㎡|m\s?2\b|m\^2|sqm\b)", tekst, re.I):
        if 10 <= int(m.group(1)) <= 500:
            return int(m.group(1))
    return None


def lees_slaapkamers(tekst: str) -> int | None:
    for patroon in (r"slaapkamer\(s\)\s*:?\s*(\d)\b", r"(?:slaapkamers|bedrooms)\s*:\s*(\d)\b",
                    r"\b(\d)\s*(?:slaapkamer|bedroom)", r"(?:slaapkamers|bedrooms)\s+(\d)\b"):
        if m := re.search(patroon, tekst, re.I):
            return int(m.group(1))
    # Alleen het totaal aantal kamers bekend: woonkamer eraf.
    if m := re.search(r"\b(\d)\s*(?:kamers?|rooms?)\b|\b(?:kamers|rooms)\s*:\s*(\d)\b", tekst, re.I):
        return max(int(m.group(1) or m.group(2)) - 1, 0)
    return None


def lees_postcode(tekst: str) -> int | None:
    m = re.search(r"\b(1[01]\d{2})\s?-?[A-Za-z]{2}\b", tekst)
    return int(m.group(1)) if m else None


WEG = re.compile(
    r"\b(gereserveerd|onder optie|under option|onder voorbehoud|under condition|rented|"
    r"niet (?:meer )?beschikbaar|no longer available|"
    r"verhuurd(?!\s+(?:door|per|aan|voor|met|als|worden|wordt)))\b", re.I)


def is_weg(tekst: str) -> bool:
    return bool(WEG.search(tekst))


def schoon(url: str) -> str:
    d = urlsplit(url)
    vraag = "&".join(p for p in d.query.split("&") if p and not p.startswith(("utm_", "gclid", "fbclid")))
    return urlunsplit((d.scheme, d.netloc.lower(), d.path, vraag, ""))


def zelfde_site(a: str, b: str) -> bool:
    def kern(u): return ".".join((urlsplit(u).hostname or "").split(".")[-2:])
    return kern(a) == kern(b)


def is_detail(url: str, pagina: str, patroon: str | None) -> bool:
    if patroon:
        return bool(re.search(patroon, url))
    if not zelfde_site(url, pagina) or urlsplit(url).path.rstrip("/") == urlsplit(pagina).path.rstrip("/"):
        return False
    laatste = urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]
    return bool(re.search(r"\d", laatste)) or laatste.count("-") >= 2


def tekst_van(knoop) -> str:
    return re.sub(r"\s+", " ", knoop.get_text(" ", strip=True).replace("\xa0", " ")).strip()


def lees_woningen(bron_html: str, pagina: str, bron: dict) -> list[Woning]:
    """Zoekt advertentielinks en pakt steeds het grootste blok dat bij één advertentie hoort.

    Dit gaat bewust niet uit van CSS-klassen: die veranderen vaak, een blok met een
    link en een prijs verandert bijna nooit.
    """
    soep = BeautifulSoup(bron_html, "lxml")
    for t in soep(["script", "style", "noscript", "template", "header", "footer", "nav"]):
        # Een <header> binnen een advertentie bevat vaak juist adres en prijs.
        if t.name in ("header", "footer") and t.find_parent(["article", "li", "a"]):
            continue
        t.decompose()
    basis = soep.find("base", href=True)
    basis_url = urljoin(pagina, basis["href"]) if basis else pagina
    patroon = bron.get("link")

    adres: dict[int, str] = {}
    for a in soep.find_all("a", href=True):
        try:
            url = schoon(urljoin(basis_url, a["href"].strip()))
        except ValueError:
            continue
        if url.startswith("http") and is_detail(url, pagina, patroon):
            adres[id(a)] = url

    beste: dict[str, tuple[int, object, str]] = {}
    for a in soep.find_all("a", href=True):
        url = adres.get(id(a))
        if not url:
            continue
        blok, tekst = a, tekst_van(a)
        for ouder in a.parents:
            if ouder.name in ("body", "html", "[document]"):
                break
            if {adres[id(x)] for x in ouder.find_all("a", href=True) if id(x) in adres} != {url}:
                break
            t = tekst_van(ouder)
            if len(t) > 1500:
                break
            blok, tekst = ouder, t
        if url not in beste or len(tekst) > beste[url][0]:
            beste[url] = (len(tekst), blok, tekst)

    woningen = []
    for url, (_, blok, tekst) in beste.items():
        prijs = lees_prijs(tekst)
        if prijs is None:
            continue
        woningen.append(Woning(
            url=url, bron=bron["naam"], titel=lees_titel(blok, url, bron.get("slug_weg")), tekst=tekst, prijs=prijs,
            m2=lees_m2(tekst), slaapkamers=lees_slaapkamers(tekst),
            postcode=lees_postcode(tekst) or lees_postcode(unquote(urlsplit(url).path).replace("-", " "))))
    return woningen


PLAATS = re.compile(r"(?:amsterdam|amstelveen|haarlem|diemen|zaandam|hoofddorp|heemstede|rotterdam|utrecht|den haag)$", re.I)


def lees_titel(blok, url: str, slug_weg: str | None = None) -> str:
    kandidaten = [tekst_van(k) for k in blok.find_all(["h1", "h2", "h3", "h4", "h5"])]
    kandidaten += [tekst_van(k) for k in blok.find_all("a")]
    for k in kandidaten:
        k = re.sub(r"(?:\s+Amsterdam)?\s+H\d{6,}$", "", k)  # objectnummer van de makelaar
        if 4 <= len(k) <= 70 and re.search(r"[a-z]{3}", k, re.I) and "€" not in k \
                and not is_weg(k) and not PLAATS.match(k) \
                and not re.match(r"(bekijk|lees|meer|view|details|toon|reageer|nieuw|beschikbaar)\b", k, re.I):
            return k
    stukken = [x for x in re.sub(r"\.html?$", "", unquote(urlsplit(url).path)).split("/") if re.search(r"[a-z]{3}", x, re.I)]
    slug = re.sub(slug_weg, "", stukken[-1]) if stukken and slug_weg else (stukken[-1] if stukken else "")
    slug = re.sub(r"\b[0-9a-f]{8,}\b", "", re.sub(r"[-+_]+", " ", slug))
    return slug.strip().title() or url


# ------------------------------------------------------------------- filteren

_DELEN_ZIN = (
    r"woning ?delers?\s+(?:zijn\s+|is\s+)?(?:wel\s+)?(?:toegestaan|welkom)|(?<!niet )geschikt voor\s*:?\s*woning ?del|"
    r"shar(?:ing|ers)\s+(?:is\s+|are\s+)?(?:allowed|possible|welcome)|(?<!not )suitable for sharing")
DELEN_JA = re.compile(
    r"(?<!geen )\bwoning ?delen\b(?!\s*(?:is\s*)?(?:niet|geen|verboden))|" + _DELEN_ZIN, re.I)
# Op de advertentiepagina staat het losse woord "woningdelen" soms in een menu. Dan telt alleen een echte zin.
DELEN_JA_STRENG = re.compile(_DELEN_ZIN, re.I)
DELEN_NEE = re.compile(
    r"woning ?del(?:en|ers?)\s*:?\s*(?:zijn\s+|is\s+)?(?:helaas\s+)?(?:niet|nee\b)|(?:geen|niet geschikt voor)\s+woning ?del|"
    r"shar(?:ing|ers)\s*:?\s*(?:is\s+|are\s+)?not\s+(?:allowed|possible)|no\s+(?:sharing|sharers|home sharers|house sharing)|"
    r"not suitable for sharing|(?:maximaal|max\.?)\s*(?:1|één|een)\s*(?:persoon|bewoner)", re.I)


def in_plaats(w: Woning, plaatsen: list[str], vaste_plaats: str | None) -> bool:
    if vaste_plaats:
        return True
    zoek = w.tekst + " " + re.sub(r"[-+_/]", " ", unquote(urlsplit(w.url).path))
    return any(re.search(rf"\b{re.escape(p)}\b", zoek, re.I) for p in plaatsen)


def past(w: Woning, f: dict, bron: dict) -> bool:
    if not in_plaats(w, f["plaatsen"], bron.get("plaats")) or is_weg(w.tekst):
        return False
    if not f["min_huur"] <= w.prijs <= f["max_huur"]:
        return False
    if w.m2 is not None and w.m2 < f["min_m2"]:
        return False
    if w.slaapkamers is not None and w.slaapkamers < f["min_slaapkamers"]:
        return False
    return not any(re.search(rf"(?<!\w){re.escape(x)}(?!\w)", w.tekst, re.I) for x in f["uitsluiten"])


PDOK = os.environ.get("PDOK_API", "https://api.pdok.nl/bzk/locatieserver/search/v3_1/free")
SOORT = re.compile(r"^(?:(?:te huur|nieuw|appartement|eengezinswoning|benedenwoning|bovenwoning|maisonnette|studio|woning|huis|"
                   r"penthouse|amsterdam)\b[\s:,-]*)+", re.I)


def straat_van(titel: str) -> str:
    return re.split(r"\s\d|,|\(|\s[–-]\s", SOORT.sub("", titel))[0].strip()


def zoek_postcode(titel: str, plaats: str, bekend: dict) -> int | None:
    """Zoekt de straat op in het adressenregister (PDOK, van de overheid) en onthoudt het antwoord."""
    straat = straat_van(titel)
    kern = lambda s: re.sub(r"[^a-z]", "", unicodedata.normalize("NFKD", s).lower())
    if len(kern(straat)) < 5:
        return None
    if straat not in bekend:
        try:
            r = requests.get(PDOK, params={"q": f"{straat} {plaats}", "fq": ["type:adres", f'woonplaatsnaam:"{plaats}"', "postcode:[* TO *]"],
                                           "fl": "straatnaam postcode", "rows": 25},
                             headers={"User-Agent": AGENT}, timeout=15)
            r.raise_for_status()
            docs = r.json()["response"]["docs"]
        except (requests.RequestException, ValueError, KeyError) as e:
            print(f"  ! adres opzoeken mislukt voor {straat}: {type(e).__name__}")
            return None  # volgende ronde opnieuw proberen
        # Niet elk adres in het register heeft een postcode: neem het eerste dat in deze straat ligt en er een heeft.
        namen = lambda d: kern(d.get("straatnaam", ""))
        bekend[straat] = next((int(d["postcode"][:4]) for d in docs if d.get("postcode") and namen(d)
                               and (namen(d) in kern(straat) or kern(straat) in namen(d))), 0)
    return bekend[straat] or None


def in_goede_buurt(w: Woning, f: dict) -> bool:
    if w.postcode:
        return not any(van <= w.postcode <= tot for van, tot in f.get("niet_postcodes", []))
    return not any(re.search(rf"(?<!\w){re.escape(b)}(?!\w)", w.tekst, re.I) for b in f.get("niet_buurten", []))


def geef_opmerkingen(w: Woning, f: dict, bron: dict) -> None:
    if DELEN_NEE.search(w.tekst):
        w.opmerkingen.append("🚫 Volgens de advertentie geen woningdelers")
    elif DELEN_JA.search(w.tekst):
        w.opmerkingen.append("✅ Woningdelen staat in de advertentie")
    if w.postcode in f.get("voorkeur_postcodes", []):
        w.opmerkingen.append("⭐ Voorkeursbuurt")
    if bron.get("particulier") and w.m2 and w.prijs / w.m2 < 16:
        w.opmerkingen.append("⚠️ Verdacht goedkoop: betaal niets voor een bezichtiging")
    onbekend = [n for n, v in (("m²", w.m2), ("slaapkamers", w.slaapkamers), ("buurt", w.postcode)) if v is None]
    if onbekend:
        w.opmerkingen.append("❔ Niet gevonden: " + " en ".join(onbekend))


# -------------------------------------------------------------------- ophalen

class Geweigerd(Exception):
    """De site wil geen bot. Dat respecteren we."""


class Robots:
    """robots.txt met ondersteuning voor * en $; de langste regel wint."""

    def __init__(self, tekst: str):
        groepen: list[tuple[list[str], list[tuple[bool, str]]]] = []
        namen, regels = [], []
        for regel in tekst.splitlines():
            sleutel, _, waarde = regel.split("#", 1)[0].partition(":")
            sleutel, waarde = sleutel.strip().lower(), waarde.strip()
            if sleutel == "user-agent":
                if regels:
                    groepen.append((namen, regels))
                    namen, regels = [], []
                namen.append(waarde.lower())
            elif sleutel in ("allow", "disallow") and namen:
                regels.append((sleutel == "allow", waarde))
        groepen.append((namen, regels))
        eigen = [r for n, rs in groepen if any(x != "*" and x and x in AGENT.lower() for x in n) for r in rs]
        self.regels = eigen or [r for n, rs in groepen if "*" in n for r in rs]

    def mag(self, url: str) -> bool:
        d = urlsplit(url)
        pad = (d.path or "/") + (f"?{d.query}" if d.query else "")
        beste = (-1, True)
        for toegestaan, patroon in self.regels:
            if not patroon:
                continue
            rx = "".join(".*" if c == "*" else re.escape(c) for c in patroon.removesuffix("$"))
            if re.match(rx + ("$" if patroon.endswith("$") else ""), pad):
                beste = max(beste, (len(patroon), toegestaan))
        return beste[1]


class Ophaler:
    def __init__(self):
        self.robots: dict[str, Robots] = {}
        self._pw = self._browser = None

    def _get(self, url: str) -> requests.Response:
        for poging in (1, 2):
            try:
                return requests.get(url, headers={"User-Agent": AGENT, "Accept-Language": "nl,en;q=0.8"}, timeout=25)
            except (requests.ConnectionError, requests.Timeout):
                if poging == 2:
                    raise
                time.sleep(3)  # een haperende verbinding krijgt één herkansing

    def controleer_robots(self, url: str) -> None:
        d = urlsplit(url)
        host = f"{d.scheme}://{d.netloc}"
        if host not in self.robots:
            r = self._get(host + "/robots.txt")
            if r.status_code in (401, 403, 429):
                raise Geweigerd(f"robots.txt geeft {r.status_code}")
            if r.status_code >= 500:
                raise ConnectionError(f"robots.txt geeft {r.status_code}")
            is_tekst = r.ok and "<html" not in r.text[:500].lower()
            self.robots[host] = Robots(r.text if is_tekst else "")
        if not self.robots[host].mag(url):
            raise Geweigerd("robots.txt staat dit niet toe")

    @staticmethod
    def _beoordeel(status: int, tekst: str) -> str:
        if status in (401, 403, 429):
            raise Geweigerd(f"site geeft {status}")
        if status >= 400:
            raise ConnectionError(f"site geeft {status}")
        if len(tekst) < 60000 and re.search(
                r"cf-chl|challenge-platform|captcha-delivery|px-captcha|Je bent bijna op de pagina|Just a moment\.\.\.", tekst):
            raise Geweigerd("site vraagt om een mens-controle")
        return tekst

    def gewoon(self, url: str) -> str:
        self.controleer_robots(url)
        r = self._get(url)
        if not zelfde_site(r.url, url):
            raise ConnectionError(f"stuurt door naar {urlsplit(r.url).hostname}")
        if "charset" not in r.headers.get("content-type", "").lower():
            r.encoding = r.apparent_encoding
        return self._beoordeel(r.status_code, r.text)

    def met_browser(self, url: str) -> str:
        """Voor sites die hun aanbod pas met JavaScript inladen."""
        self.controleer_robots(url)
        if self._browser is None:
            from playwright.sync_api import sync_playwright
            self._pw = sync_playwright().start()
            self._browser = self._pw.chromium.launch(channel="chrome")
        pagina = self._browser.new_page(user_agent=AGENT, locale="nl-NL")
        try:
            pagina.route("**/*", lambda r: r.abort() if r.request.resource_type in ("image", "font", "media") else r.continue_())
            antwoord = pagina.goto(url, wait_until="domcontentloaded", timeout=30000)
            # Wachten tot het aantal links en prijzen 2 seconden gelijk blijft (hooguit 15 s).
            vorige, gelijk = None, 0
            for _ in range(30):
                pagina.wait_for_timeout(500)
                nu = pagina.evaluate("[document.links.length, (document.body?.innerText.match(/€\\s*\\d/g) || []).length]")
                gelijk = gelijk + 1 if nu == vorige else 0
                vorige = nu
                if gelijk >= (4 if nu[1] else 12):
                    break
            return self._beoordeel(antwoord.status if antwoord else 200, pagina.content())
        finally:
            pagina.close()

    def sluit(self) -> None:
        if self._browser:
            self._browser.close()
            self._pw.stop()


def paginas(bron: dict, eerste_keer: bool) -> list[str]:
    """Pagina 1 elke ronde; de rest van een lange lijst bij toerbeurt."""
    lijst = [bron["url"], *bron.get("ook", [])]
    if "volgende" in bron:
        rest = [bron["volgende"].format(n=n) for n in range(2, bron["max_pagina"] + 1)]
        per_ronde = 8
        if eerste_keer or len(rest) <= per_ronde:
            lijst += rest
        else:
            groepen = -(-len(rest) // per_ronde)
            begin = (int(time.time()) // 3600 % groepen) * per_ronde
            lijst += rest[begin:begin + per_ronde]
    return lijst


def lees_bron(bron: dict, haal, eerste_keer: bool) -> list[Woning]:
    gevonden: dict[str, Woning] = {}
    for i, url in enumerate(paginas(bron, eerste_keer)):
        if i:
            time.sleep(bron.get("pauze", 1.0))
        try:
            nieuw = lees_woningen(haal(url), url, bron)
        except (Geweigerd, requests.RequestException, ConnectionError):
            if i == 0:
                raise
            break
        if not nieuw and eerste_keer and i > len(bron.get("ook", [])):
            break  # voorbij de laatste pagina
        for w in nieuw:
            gevonden.setdefault(w.url, w)
    return list(gevonden.values())


def lees_advertentie(w: Woning, ophaler: Ophaler, f: dict) -> bool:
    """Leest de advertentie zelf. Geeft False als daar iets in staat waardoor hij toch afvalt."""
    try:
        soep = BeautifulSoup(ophaler.gewoon(w.url), "lxml")
    except (Geweigerd, requests.RequestException, ConnectionError):
        return True  # niet te lezen: dan telt alleen het overzicht
    for t in soep(["script", "style", "noscript", "nav", "footer"]):
        t.decompose()
    tekst = tekst_van(soep)
    # Vanaf de titel, en niet te ver: onderaan staan vaak andere woningen.
    kop = soep.find("h1")
    begin = max(tekst.find(tekst_van(kop)), 0) if kop else 0
    tekst = tekst[begin:begin + 7000]
    if w.m2 is None and (m := re.search(r"(?:woon|gebruiks)?oppervlakte?[^\d]{0,30}(\d{2,3})\b|living (?:area|space)[^\d]{0,20}(\d{2,3})\b", tekst, re.I)):
        w.m2 = int(m.group(1) or m.group(2))
    w.m2 = w.m2 or lees_m2(tekst)
    if w.slaapkamers is None:
        w.slaapkamers = lees_slaapkamers(tekst)
    w.postcode = w.postcode or lees_postcode(tekst)
    if m := DELEN_NEE.search(tekst) or DELEN_JA_STRENG.search(tekst):
        w.tekst += f" {m.group(0)}"
    return in_goede_buurt(w, f) and (w.m2 or 999) >= f["min_m2"] and (9 if w.slaapkamers is None else w.slaapkamers) >= f["min_slaapkamers"]


# ----------------------------------------------------------------------- mail

def lees_mail(cfg: dict) -> list[Woning]:
    """Leest (alleen-lezen) de alertmails van sites die geen bots toelaten."""
    gebruiker, wachtwoord = os.environ.get("MAIL_GEBRUIKER"), os.environ.get("MAIL_WACHTWOORD")
    if not gebruiker or not wachtwoord:
        return []
    woningen = []
    with imaplib.IMAP4_SSL(cfg.get("server", "imap.gmail.com")) as post:
        post.login(gebruiker, wachtwoord)
        post.select("INBOX", readonly=True)
        maanden = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
        d = dt.date.today() - dt.timedelta(days=1)
        for afzender in cfg["afzenders"]:
            _, nummers = post.search(None, "SINCE", f"{d.day}-{maanden[d.month - 1]}-{d.year}", "FROM", f'"{afzender}"')
            for nummer in nummers[0].split()[-20:]:
                _, inhoud = post.fetch(nummer, "(BODY.PEEK[])")
                woningen += woningen_uit_mail(inhoud[0][1], afzender)
    return woningen


def woningen_uit_mail(ruw: bytes, afzender: str) -> list[Woning]:
    bericht = email.message_from_bytes(ruw, policy=email.policy.default)
    deel = bericht.get_body(preferencelist=("html",))
    if deel is None:
        return []
    # Links in mails zijn vaak omleidingen, dus hier telt elke link met een prijs erbij.
    uit = lees_woningen(deel.get_content(), f"https://{afzender}/", {"naam": f"mail van {afzender}", "link": r"^https?://"})
    return [w for w in uit if w.vingerafdruk]


# ------------------------------------------------------------------- Telegram

class Telegram:
    def __init__(self, droog: bool):
        self.token = os.environ.get("TELEGRAM_TOKEN", "").strip()
        self.chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
        self.droog = droog

    def roep(self, methode: str, **data) -> dict:
        for _ in range(3):
            try:
                r = requests.post(f"{TELEGRAM}/bot{self.token}/{methode}", json=data, timeout=20)
                antwoord = r.json()
            except (requests.RequestException, ValueError) as e:
                # Nooit de fout zelf printen: daar staat de URL met het token in.
                print(f"  ! Telegram niet bereikbaar ({type(e).__name__})")
                time.sleep(2)
                continue
            if r.status_code == 429:
                time.sleep(antwoord.get("parameters", {}).get("retry_after", 5) + 1)
                continue
            if not r.ok:
                print(f"  ! Telegram weigert: {antwoord.get('description', r.status_code)}")
            return antwoord
        return {"ok": False}

    def stuur(self, tekst: str, url: str | None = None, stil: bool = False) -> bool:
        if self.droog:
            print("\n" + re.sub(r"<[^>]+>", "", tekst) + (f"\n{url}" if url else ""))
            return True
        extra = {"reply_markup": {"inline_keyboard": [[{"text": "Bekijk en reageer", "url": url}]]}} if url else {}
        return bool(self.roep("sendMessage", chat_id=self.chat, text=tekst, parse_mode="HTML",
                              link_preview_options={"is_disabled": not url}, disable_notification=stil, **extra).get("ok"))

    def test_chat(self) -> int:
        """Print alleen het soort chat: de logs van een openbare repo zijn voor iedereen te lezen."""
        soort = self.roep("getChat", chat_id=self.chat).get("result", {}).get("type")
        print(f"Soort chat: {soort or 'niet gevonden'}")
        return 0 if soort in ("group", "supergroup") else 1

    def meld_chat_ids(self) -> int:
        chats = {}
        for u in self.roep("getUpdates").get("result", []):
            bericht = u.get("message") or u.get("my_chat_member") or {}
            if chat := bericht.get("chat"):
                chats[chat["id"]] = chat
        for cid in chats:
            self.roep("sendMessage", chat_id=cid, text=f"Dit is het chat-ID voor TELEGRAM_CHAT_ID:\n{cid}")
        return len(chats)


def euro(n: int) -> str:
    return "€" + f"{n:,}".replace(",", ".")


def kenmerken(w: Woning) -> str:
    delen = [euro(w.prijs)]
    if w.m2:
        delen.append(f"{w.m2} m²")
    if w.slaapkamers is not None:
        delen.append(f"{w.slaapkamers} slaapkamer" + ("s" if w.slaapkamers != 1 else "") if w.slaapkamers else "studio")
    return " · ".join(delen)


def bericht(w: Woning) -> str:
    regels = [f"🏠 <b>{html.escape(w.titel)}</b>", kenmerken(w), *w.opmerkingen, f"<i>via {html.escape(w.bron)}</i>"]
    return "\n".join(regels)


def lijstbericht(kop: str, woningen: list[Woning]) -> list[str]:
    berichten, huidig = [], kop
    for w in woningen:
        delen = "".join(f" {o[0]} delen" for o in w.opmerkingen if o[0] in "✅🚫")
        regel = f'\n\n<a href="{html.escape(w.url)}">{html.escape(w.titel)}</a>\n{kenmerken(w)}{delen}'
        if len(huidig) + len(regel) > 3800:
            berichten.append(huidig)
            huidig = kop + " (vervolg)"
        huidig += regel
    return berichten + [huidig]


# ---------------------------------------------------------------------- ronde

def stuur_lijst(tg: Telegram, kop: str, woningen: list[tuple[str, Woning]]) -> bool:
    gesorteerd = sorted((w for _, w in woningen), key=lambda w: w.prijs)
    return all(tg.stuur(t) for t in lijstbericht(kop, gesorteerd))


def laad_staat() -> dict:
    basis = {"gemeld": {}, "afgevallen": {}, "vingerafdrukken": {}, "bronnen": {}, "straten": {}}
    if STAAT.exists():
        basis |= json.loads(STAAT.read_text("utf-8"))
    return basis


def bewaar_staat(s: dict) -> None:
    grens = (dt.date.today() - dt.timedelta(days=365)).isoformat()
    for lijst in ("gemeld", "afgevallen"):
        s[lijst] = {k: v for k, v in s[lijst].items() if v >= grens}
    s["vingerafdrukken"] = {k: v for k, v in s["vingerafdrukken"].items() if v[1] >= grens}
    STAAT.parent.mkdir(exist_ok=True)
    tijdelijk = STAAT.with_suffix(".tmp")
    tijdelijk.write_text(json.dumps(s, ensure_ascii=False, indent=1, sort_keys=True), "utf-8")
    tijdelijk.replace(STAAT)


KOLOMMEN = ["Eerst gezien", "Laatst gezien", "Woning", "Huur", "m2", "Slaapkamers", "Site", "Link"]


def werk_catalogus_bij(woningen: list[tuple[str, Woning]], staat: dict) -> int:
    """Houdt in data/catalogus.csv bij welke woningen al in de groep zijn gezet. Nieuwste bovenaan."""
    pad = STAAT.with_name(CATALOGUS)
    rijen = {}
    if pad.exists():
        with pad.open(encoding="utf-8", newline="") as f:
            rijen = {r["Link"]: r for r in csv.DictReader(f)}
    for sleutel, w in woningen:
        if sleutel not in staat["gemeld"]:
            continue
        oud = rijen.get(w.url, {})
        rijen[w.url] = {"Eerst gezien": oud.get("Eerst gezien") or VANDAAG, "Laatst gezien": VANDAAG, "Woning": w.titel, "Huur": w.prijs,
                        "m2": w.m2 or oud.get("m2", ""), "Slaapkamers": oud.get("Slaapkamers", "") if w.slaapkamers is None else w.slaapkamers,
                        "Site": w.bron, "Link": w.url}
    volgorde = sorted(rijen.values(), key=lambda r: r["Woning"])
    volgorde.sort(key=lambda r: r["Eerst gezien"], reverse=True)
    pad.parent.mkdir(exist_ok=True)
    with pad.open("w", encoding="utf-8", newline="") as f:
        schrijver = csv.DictWriter(f, KOLOMMEN)
        schrijver.writeheader()
        schrijver.writerows(volgorde)
    return len(rijen)


def haal_alles(bronnen: list[dict], staat: dict, controle: bool) -> list[tuple[dict, list[Woning], str]]:
    """Geeft per bron: (bron, woningen, status). Eén kapotte bron stopt de rest nooit."""
    nu, ophaler = time.time(), Ophaler()
    uit: dict[str, tuple[list[Woning], str]] = {}

    def info(b):
        return staat["bronnen"].setdefault(b["naam"], {})

    def probeer(b, haal):
        try:
            ws = lees_bron(b, haal, "gestart" not in info(b) and not controle)
            return ws, "werkt" if ws else "leeg"
        except Geweigerd as e:
            return [], f"geweigerd: {e}"
        except Exception as e:
            reden = str(e) if isinstance(e, ConnectionError) and not isinstance(e, requests.RequestException) else type(e).__name__
            if isinstance(e, requests.RequestException) or reden == "Error":
                diep = re.findall(r"Name or service|refused|reset|timed out|unreachable|CERTIFICATE\w*|net::\w+|Timeout", str(e))
                reden += f" ({diep[-1]})" if diep else ""
            return [], f"fout: {reden}"[:120]

    actief = []
    for b in bronnen:
        if not controle and info(b).get("pauze_tot", 0) > nu:
            uit[b["naam"]] = ([], "gepauzeerd: site weigerde de bot")
        else:
            actief.append(b)

    gewoon = [b for b in actief if not (b.get("browser") or info(b).get("browser"))]
    with ThreadPoolExecutor(8) as pool:
        for b, r in zip(gewoon, pool.map(lambda b: probeer(b, ophaler.gewoon), gewoon)):
            uit[b["naam"]] = r

    # Leeg zonder browser? Dan laadt de site het aanbod waarschijnlijk met JavaScript.
    # Dat proberen we één keer per dag, en onthouden we als het werkt.
    for b in actief:
        zeker = b.get("browser") or info(b).get("browser")
        proef = uit.get(b["naam"], ([], ""))[1] == "leeg" and (controle or info(b).get("browser_geprobeerd") != VANDAAG)
        if zeker or proef:
            resultaat = probeer(b, ophaler.met_browser)
            info(b)["browser_geprobeerd"] = VANDAAG
            if zeker or resultaat[1] == "werkt":
                uit[b["naam"]] = resultaat
            if proef and resultaat[1] == "werkt" and not info(b).get("laatst_ok"):
                info(b)["browser"] = True
    ophaler.sluit()

    for b in actief:
        ws, status = uit[b["naam"]]
        if status.startswith("geweigerd"):
            info(b)["pauze_tot"] = int(nu + 86400)
        else:
            info(b).pop("pauze_tot", None)
        if ws:
            info(b)["laatst_ok"] = VANDAAG
        info(b)["status"] = status
    return [(b, *uit[b["naam"]]) for b in bronnen]


def nu_nl() -> dt.datetime:
    return dt.datetime.now(ZoneInfo("Europe/Amsterdam"))


def sluit_dag_af(staat: dict, tg: Telegram, aantal_nieuw: int, werkend: int, totaal: int) -> None:
    """Eén keer per dag, na de laatste ronde: laat zien dat de bot nog aanstaat."""
    nu = nu_nl()
    dag = staat.get("dag", {})
    if dag.get("datum") != nu.date().isoformat():
        dag = {"datum": nu.date().isoformat(), "nieuw": 0, "rondes": 0, "afgesloten": False}
    dag["nieuw"] += aantal_nieuw
    dag["rondes"] += 1
    staat["dag"] = dag
    if nu.hour < LAATSTE_UUR or dag["afgesloten"]:
        return
    n = dag["nieuw"]
    kop = "Vandaag geen nieuwe woningen gevonden." if n == 0 else f"Vandaag {n} nieuwe woning{'en' if n != 1 else ''} gevonden."
    dag["afgesloten"] = tg.stuur(
        f"🌙 <b>{kop}</b>\nDe bot staat aan: {dag['rondes']} keer gekeken, {werkend} van de {totaal} sites werkten in de laatste ronde. "
        "Morgen om 9 uur kijk ik weer.", stil=True)


def vergeet(w: Woning, staat: dict) -> None:
    """Versturen mislukt: volgende ronde opnieuw proberen."""
    for afdruk in (w.vingerafdruk, w.adresafdruk):
        staat["vingerafdrukken"].pop(afdruk, None)


def ronde(cfg: dict, bronnen: list[dict], droog: bool, alles: bool = False) -> int:
    f, staat, tg = cfg["filters"], laad_staat(), Telegram(droog)
    if not droog and not (tg.token and tg.chat):
        # Geen fout: anders mailt GitHub je steeds zolang de bot niet is ingesteld.
        print("::warning::TELEGRAM_TOKEN of TELEGRAM_CHAT_ID ontbreekt nog. Zie README.md.")
        return 0

    al_gemeld, al_gestart, al_afdruk, passend = {}, {}, {}, []
    if droog or alles:  # ook tonen wat al eens gemeld is; daarna weer onthouden
        al_gemeld, al_afdruk = staat["gemeld"], staat["vingerafdrukken"]
        al_gestart = {n: i.pop("gestart") for n, i in staat["bronnen"].items() if "gestart" in i}
        staat["gemeld"], staat["vingerafdrukken"] = {}, {}

    resultaten = haal_alles(bronnen, staat, controle=False)
    try:
        post = lees_mail(cfg["mail"])
    except Exception as e:
        post = []
        print(f"  ! mail lezen mislukt ({type(e).__name__}): controleer MAIL_GEBRUIKER en MAIL_WACHTWOORD")
    if post:
        resultaten.append(({"naam": "mail"}, post, "werkt"))
        staat["bronnen"].setdefault("mail", {})["laatst_ok"] = VANDAAG

    start, nieuw, verkeerde_buurt = [], [], 0
    for bron, woningen, status in resultaten:
        info = staat["bronnen"].setdefault(bron["naam"], {})
        treffers = 0
        for w in woningen:
            sleutel = f"mail:{w.vingerafdruk}" if bron["naam"] == "mail" else w.url
            if not past(w, f, bron):
                continue
            w.postcode = w.postcode or zoek_postcode(w.titel, bron.get("plaats") or f["plaatsen"][0], staat["straten"])
            if not in_goede_buurt(w, f):
                verkeerde_buurt += 1
                if droog:
                    print(f"  - buurt: {w.titel} ({w.postcode or 'op naam'})")
                continue
            if sleutel in staat["afgevallen"]:
                staat["afgevallen"][sleutel] = VANDAAG
                continue
            treffers += 1
            passend.append((sleutel, w))
            if sleutel in staat["gemeld"]:
                staat["gemeld"][sleutel] = VANDAAG
                for afdruk in filter(None, (w.vingerafdruk, w.adresafdruk)):
                    staat["vingerafdrukken"].setdefault(afdruk, [w.bron, VANDAAG])
                continue
            eerder = staat["vingerafdrukken"].get(w.vingerafdruk)
            if w.vingerafdruk and eerder and eerder[0] != w.bron:
                staat["gemeld"][sleutel] = VANDAAG  # al gemeld via een andere site
                continue
            if w.adresafdruk and staat["vingerafdrukken"].get(w.adresafdruk, [None])[0] == w.bron:
                staat["gemeld"][sleutel] = VANDAAG  # dezelfde site heeft hem opnieuw geplaatst
                continue
            if w.adresafdruk:
                staat["vingerafdrukken"][w.adresafdruk] = [w.bron, VANDAAG]
            if w.vingerafdruk:
                staat["vingerafdrukken"].setdefault(w.vingerafdruk, [w.bron, VANDAAG])
            w.bronregels = bron
            (nieuw if "gestart" in info else start).append((sleutel, w))
        print(f"{bron['naam']:28} {status:40} {len(woningen):4} gelezen, {treffers:3} passen")

    # Van nieuwe woningen de advertentie zelf lezen: die vult m², slaapkamers en regels aan.
    # Bij het startoverzicht alleen als het aantal slaapkamers nog onbekend is.
    te_lezen = [p for p in nieuw + [p for p in start if p[1].slaapkamers is None] if p[1].bronregels["naam"] != "mail"]
    ophaler = Ophaler()
    with ThreadPoolExecutor(6) as pool:
        goed = dict(zip([s for s, _ in te_lezen], pool.map(lambda p: lees_advertentie(p[1], ophaler, f), te_lezen)))
    for s in [s for s, ok in goed.items() if not ok]:
        staat["afgevallen"][s] = VANDAAG
    nieuw = [p for p in nieuw if goed.get(p[0], True)]
    start = [p for p in start if goed.get(p[0], True)]
    for _, w in nieuw + start:
        geef_opmerkingen(w, f, w.bronregels)

    # Eén nieuwe woning: een bericht met knop. Meer tegelijk: samen in één bericht.
    # Van een nieuwe site komt het bestaande aanbod in een eigen overzicht.
    fouten = 0
    if len(nieuw) == 1:
        pakketten = [(nieuw, lambda: tg.stuur(bericht(nieuw[0][1]), nieuw[0][1].url))]
    else:
        pakketten = [(nieuw, lambda: stuur_lijst(tg, f"🏠 <b>{len(nieuw)} nieuwe woningen</b>", nieuw))]
    pakketten.append((start, lambda: stuur_lijst(tg, f"📋 <b>{len(start)} woningen die nu al online staan en passen</b>", start)))
    for pakket, verstuur in pakketten:
        if not pakket:
            continue
        if verstuur():
            staat["gemeld"].update({s: VANDAAG for s, _ in pakket})
        else:
            fouten += 1
            for _, w in pakket:
                vergeet(w, staat)

    if not fouten:
        for bron, woningen, _ in resultaten:
            if woningen:
                staat["bronnen"][bron["naam"]].setdefault("gestart", VANDAAG)
    staat["gemeld"] = al_gemeld | staat["gemeld"]
    staat["vingerafdrukken"] = al_afdruk | staat["vingerafdrukken"]
    for naam, datum in al_gestart.items():
        staat["bronnen"][naam].setdefault("gestart", datum)
    waarschuw_bij_stilte(staat, bronnen, tg)
    if not droog:
        sluit_dag_af(staat, tg, sum(s in staat["gemeld"] for s, _ in nieuw),
                     sum(bool(ws) for b, ws, _ in resultaten if b["naam"] != "mail"), len(bronnen))
        bewaar_staat(staat)
        print(f"\nCatalogus: {werk_catalogus_bij(passend, staat)} woningen.")
    if droog:
        print("  straten:", ", ".join(f"{k}={v}" for k, v in sorted(staat["straten"].items())))
    print(f"\n{len(nieuw)} nieuw, {len(start)} uit bestaand aanbod, {verkeerde_buurt} overgeslagen vanwege de buurt.")
    return 1 if fouten else 0


def waarschuw_bij_stilte(staat: dict, bronnen: list[dict], tg: Telegram) -> None:
    grens = (dt.date.today() - dt.timedelta(days=2)).isoformat()
    stil = []
    for b in bronnen:
        info = staat["bronnen"].get(b["naam"], {})
        if info.get("laatst_ok", "9999") < grens and not info.get("stilte_gemeld"):
            stil.append((b["naam"], info))
        elif info.get("laatst_ok", "") >= grens:
            info.pop("stilte_gemeld", None)
    if stil and tg.stuur("🔧 Deze bronnen leveren al 2 dagen niets meer op: "
                         + html.escape(", ".join(n for n, _ in stil))
                         + ". Waarschijnlijk is de site veranderd."):
        for _, info in stil:
            info["stilte_gemeld"] = True


def controle(cfg: dict, bronnen: list[dict]) -> int:
    staat = laad_staat()
    regels = ["| Bron | Status | Gelezen | Past | Voorbeeld |", "|---|---|---:|---:|---|"]
    werkt = 0
    for bron, ws, status in haal_alles(bronnen, staat, controle=True):
        goed = [w for w in ws if past(w, cfg["filters"], bron)]
        werkt += bool(ws)
        vb = f"{ws[0].titel}, {kenmerken(ws[0])}".replace("|", "/") if ws else ""
        browser = " (met browser)" if staat["bronnen"][bron["naam"]].get("browser") or bron.get("browser") else ""
        regels.append(f"| {bron['naam']} | {status}{browser if ws else ''} | {len(ws)} | {len(goed)} | {vb} |")
    if os.environ.get("MAIL_GEBRUIKER"):
        try:
            regels.append(f"| mail | werkt | {len(lees_mail(cfg['mail']))} | | |")
        except Exception as e:
            regels.append(f"| mail | fout: {type(e).__name__} | 0 | | |")
    tabel = "\n".join(regels)
    print(tabel)
    print(f"\n{werkt} van {len(bronnen)} bronnen werken.")
    if pad := os.environ.get("GITHUB_STEP_SUMMARY"):
        Path(pad).write_text(f"## {werkt} van {len(bronnen)} bronnen werken\n\n{tabel}\n", "utf-8")
    tg = Telegram(False)
    if tg.token and tg.chat:
        tg.stuur(f"👋 Woningbot is verbonden. {werkt} van {len(bronnen)} bronnen werken.")
    bewaar_staat(staat)
    return 0 if werkt else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    keuze = ap.add_mutually_exclusive_group()
    for vlag in ("--controle", "--chat-id", "--droog", "--alles", "--chat-test"):
        keuze.add_argument(vlag, action="store_true")
    a = ap.parse_args()
    cfg = tomllib.loads((MAP / "config.toml").read_text("utf-8"))
    bronnen = [b for b in tomllib.loads((MAP / "bronnen.toml").read_text("utf-8"))["bron"] if b.get("aan", True)]
    if a.chat_test:
        return Telegram(False).test_chat()
    if a.chat_id:
        n = Telegram(False).meld_chat_ids()
        print(f"Chat-ID gestuurd naar {n} chat(s)." if n else
              "Geen chats gevonden. Stuur eerst /start in de groep met je bot en probeer het opnieuw.")
        return 0 if n else 1
    return controle(cfg, bronnen) if a.controle else ronde(cfg, bronnen, a.droog, a.alles)


if __name__ == "__main__":
    sys.exit(main())
