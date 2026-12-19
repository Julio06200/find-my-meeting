"""Veille presse gratuite (sans IA) : Bing News RSS et Google News RSS, pour les 22 candidats.

Bing donne le lien direct vers l'article et son chapô (« Bruno Retailleau sera à Belfort le
mardi 22 décembre pour une réunion publique… »). Google News couvre plus de titres de presse
locale mais ne donne que le titre. On extrait date + commune + (lieu, heure) des phrases qui
ANNONCENT un rendez-vous public à venir. Règles de prudence :
  - la date doit être >= aujourd'hui et >= date de publication de l'article ;
  - la commune doit exister (geo.api.gouv.fr) ;
  - la phrase doit citer le candidat et parler d'un rendez-vous public (meeting, réunion…) ;
  - les phrases au passé, les plateaux télé et les dates de scrutin sont ignorés ;
  - un événement trouvé ainsi est toujours « à confirmer » (source presse).

Tout ce qui ressemble à une annonce sans être complet (ville ou date manquante) est écrit
dans scraper/press_leads.json : la veille Claude du matin part de cette liste.
"""

from __future__ import annotations

import datetime as dt
import html as htmllib
import json
import re
import time
import unicodedata
import urllib.parse
import urllib.request
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Dict, List, Optional

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"
LEADS_FILE = Path(__file__).resolve().parent / "press_leads.json"

MONTHS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre", "décembre"]
WEEKDAYS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
EXPLICIT = re.compile(r"(?:\b(" + "|".join(WEEKDAYS) + r")\s+)?\b(\d{1,2})(?:er)?\s+(" + "|".join(MONTHS) + r")(?:\s+(20\d\d))?", re.I)
RELATIVE = re.compile(r"\b(?:(ce|cet|dès|prochain|ce prochain)\s+)?(" + "|".join(WEEKDAYS) + r")\b(?!\s+\d)(\s+prochain)?", re.I)

PAST = re.compile(r"\b(?:a été|ont été|était|étaient|a tenu|a fait étape|s'est|se sont|avait|a réuni|a rassemblé|a lancé|"
                  r"est venu|est venue|a présenté|a défendu|a été accueilli|a reçu|a débattu|a participé|a rencontré|"
                  r"a échangé|a visité|résumé|replay|revivez|ce qu'il faut retenir|en images|en vidéo)\b", re.I)
OFFTOPIC = re.compile(r"\b(?:invitée?|émission|plateau|interview|sondage|premier tour|second tour|scrutin|LCI|BFM\w*|TF1|"
                      r"France ?2|France ?Inter|RTL|CNews|franceinfo|Europe ?1|RMC|dédicace|livre|procès|tribunal|"
                      r"audience|vote des militants|primaire|annul\w*|report\w*)\b", re.I)
GATHERING = re.compile(r"\b(?:meeting|réunion|rencontre|débat|conférence|rassemblement|échanger|échange|dialogue|questions|"
                       r"militants|sympathisants|habitants|public|grand tour|tournée|vœux|voeux|campagne)\b", re.I)
VENUE = re.compile(r"\b((?:salle|centre|espace|parc|palais|théâtre|maison|halle|halles|auditorium|gymnase|complexe|"
                   r"zénith|dôme|amphithéâtre|chapiteau|hôtel|foyer|château|domaine|grange|cinéma|casino|arènes|"
                   r"parc des expositions|cité)\b[^,.;:()«»\"]{2,60})", re.I)
VENUE_STOP = re.compile(r"\s+(?:à|ce|cet|le|dès|pour|afin|avec|devant|lors|où|qui|en présence|vers)\s.*$", re.I)
TIME = re.compile(r"\b(?:à|dès|vers|de)\s+(\d{1,2})\s*h\s*(\d{2})?\b", re.I)
CITY = re.compile(r"\b(?:à|À|au|Au)\s+((?:[A-ZÉÈÊÎÔÂ][\w'’\-]+)(?:(?:\s|-)(?:sur|sous|en|le|la|les|de|du|des|lès|lez|d['’]|l['’])?"
                  r"(?:\s|-)?[A-ZÉÈÊÎÔÂ][\w'’\-]+)*)")
NOT_PLACES = {"matignon", "elysee", "l'elysee", "bercy", "beauvau", "senat", "assemblee", "strasbourg europe", "bruxelles",
              "france", "presidentielle", "noel", "paques"}
VISIT = re.compile(r"\b(?:de passage|en visite|en déplacement|se rendra|sera à|sera en|sera dans|viendra|attendue? à|attendue? en|"
                   r"attendue? dans|fera étape|fera halte|en campagne)\b", re.I)
SUPPORT = re.compile(r"\b(?:soutien|porte-parole|représentant|représentante|comité|sans le candidat|en l'absence)\b", re.I)


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[’`]", "'", s)


def get(url: str, timeout: int = 20) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "fr-FR,fr;q=0.9"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", errors="replace")


def tag(block: str, name: str) -> str:
    m = re.search(rf"<{name}[^>]*>(.*?)</{name}>", block, re.S)
    v = m.group(1) if m else ""
    v = re.sub(r"^<!\[CDATA\[|\]\]>$", "", v.strip())
    return re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", " ", htmllib.unescape(v)))).strip()


def pub_date(s: str) -> Optional[dt.date]:
    try:
        return (parsedate_to_datetime(s) + dt.timedelta(hours=1)).date()
    except Exception:
        return None


# --------------------------------------------------------------------------- flux

def bing(query: str) -> List[dict]:
    url = "https://www.bing.com/news/search?" + urllib.parse.urlencode(
        {"q": query, "format": "rss", "setlang": "fr", "cc": "FR", "qft": 'sortbydate="1"'})
    out = []
    for it in re.findall(r"<item>(.*?)</item>", get(url), re.S):
        link = tag(it, "link")
        m = re.search(r"[?&]url=([^&]+)", link)
        link = urllib.parse.unquote(m.group(1)) if m else link
        out.append({"title": tag(it, "title"), "desc": tag(it, "description"), "url": link,
                    "source": tag(it, "News:Source") or urllib.parse.urlparse(link).netloc.replace("www.", ""),
                    "pub": pub_date(tag(it, "pubDate")), "via": "bing"})
    return out


def gnews(query: str) -> List[dict]:
    url = "https://news.google.com/rss/search?" + urllib.parse.urlencode({"q": query, "hl": "fr", "gl": "FR", "ceid": "FR:fr"})
    out = []
    for it in re.findall(r"<item>(.*?)</item>", get(url), re.S):
        title, source = tag(it, "title"), tag(it, "source")
        if source and title.endswith(" - " + source):
            title = title[: -len(source) - 3]
        out.append({"title": title, "desc": "", "url": tag(it, "link"), "source": source or "Google News",
                    "pub": pub_date(tag(it, "pubDate")), "via": "google"})
    return out


# --------------------------------------------------------------------------- communes

_communes: Dict[str, Optional[str]] = {}


def commune(name: str) -> Optional[str]:
    """Nom officiel de la commune si `name` en est une (la plus peuplée en cas d'homonymie)."""
    key = norm(name)
    if key in NOT_PLACES or len(key) < 3:
        return None
    if key not in _communes:
        _communes[key] = None
        url = "https://geo.api.gouv.fr/communes?" + urllib.parse.urlencode(
            {"nom": name, "fields": "nom,population", "boost": "population", "limit": 5})
        try:
            for c in json.loads(get(url, 15)):
                if norm(c["nom"]).replace("-", " ") == key.replace("-", " "):
                    _communes[key] = c["nom"]
                    break
        except Exception:
            pass
        time.sleep(0.05)
    return _communes[key]


def commune_from_insee(code: str) -> Optional[str]:
    try:
        return json.loads(get(f"https://geo.api.gouv.fr/communes/{code}?fields=nom", 15)).get("nom")
    except Exception:
        return None


def find_city(sentence: str, item: dict) -> Optional[str]:
    for m in CITY.finditer(sentence):
        words = m.group(1).split()
        prefix = "Le " if m.group(0)[:2].lower() == "au" else ""
        # « à Belfort Bruno… » : on essaie le groupe le plus long puis on raccourcit
        for n in range(len(words), 0, -1):
            name = commune(prefix + " ".join(words[:n]).strip("'’-"))
            if name:
                return name
    title = item["title"]
    m = re.match(r"^([A-ZÉÈ][\w'’\- ]{2,40}?)\s*[:.]\s", title)  # « Nîmes : Bruno Retailleau sera… »
    if m:
        name = commune(m.group(1))
        if name:
            return name
    m = re.search(r"actu\.fr/[^/]+/[^/]+_(\d[\dAB]\d{3})/", item["url"])  # actu.fr/…/herblay-sur-seine_95306/
    if m:
        return commune_from_insee(m.group(1))
    return None


# --------------------------------------------------------------------------- dates

def find_date(sentence: str, pub: dt.date) -> Optional[dt.date]:
    m = EXPLICIT.search(sentence)
    if m:
        day, month = int(m.group(2)), MONTHS.index(m.group(3).lower()) + 1
        years = [int(m.group(4))] if m.group(4) else [pub.year, pub.year + 1]
        for y in years:
            try:
                d = dt.date(y, month, day)
            except ValueError:
                return None
            if d >= pub - dt.timedelta(days=1) or m.group(4):
                if m.group(1) and d.weekday() != WEEKDAYS.index(m.group(1).lower()):
                    return None  # jour de semaine incohérent : on ne devine pas
                return d
        return None
    if re.search(r"\b(?:ce soir|aujourd'hui|ce jour|cet après-midi|ce matin)\b", sentence, re.I):
        return pub
    if re.search(r"\bdemain\b", sentence, re.I):
        return pub + dt.timedelta(days=1)
    m = RELATIVE.search(sentence)
    if m:
        delta = (WEEKDAYS.index(m.group(2).lower()) - pub.weekday()) % 7
        if delta == 0 and (m.group(3) or (m.group(1) or "").lower() in ("prochain", "ce prochain")):
            delta = 7
        return pub + dt.timedelta(days=delta)
    return None


# --------------------------------------------------------------------------- extraction

def sentences(item: dict) -> List[str]:
    text = item["title"] + ". " + item["desc"]
    return [s.strip() for s in re.split(r"(?<=[.!?…])\s+|\s+[|]\s+", text) if len(s.strip()) > 8]


def surname_of(c: dict) -> str:
    s = c.get("surname") or c["name"].split(" ", 1)[-1]
    return norm(re.sub(r"^(?:de|d')\s+", "", s))


def extract(item: dict, c: dict, today: dt.date) -> tuple[Optional[dict], Optional[dict]]:
    """Renvoie (événement, piste). L'un des deux au plus."""
    sur = surname_of(c)
    pub = item["pub"] or today
    if pub < today - dt.timedelta(days=21):
        return None, None
    ttl = norm(item["title"])
    best_lead = None
    for s in sentences(item):
        ns = norm(s)
        mentions = sur in ns or (sur in ttl and re.match(r"^(?:il|elle|le candidat|la candidate|l'ancien|l'ancienne)\b", ns))
        if not mentions or PAST.search(s) or OFFTOPIC.search(s):
            continue
        d = find_date(s, pub)
        if not d or d < today or d < pub or d > today + dt.timedelta(days=150):
            continue
        city = find_city(s, item)
        gathering = GATHERING.search(s) or GATHERING.search(item["title"])
        visit = VISIT.search(s) or VISIT.search(item["title"])
        if not (city and (gathering or visit)):
            best_lead = best_lead or {"candidate_id": c["id"], "date": d.isoformat(), "city": city, "text": s[:300],
                                      "title": item["title"], "url": item["url"], "source": item["source"]}
            continue
        return build(c, item, s, d, city, pub), None
    return None, best_lead


def build(c: dict, item: dict, s: str, d: dt.date, city: str, pub: dt.date, kind: Optional[str] = None) -> dict:
    tm = TIME.search(s)
    hour = f"{int(tm.group(1)):02d}:{tm.group(2) or '00'}" if tm and int(tm.group(1)) < 24 else None
    vm = VENUE.search(s)
    venue = VENUE_STOP.sub("", vm.group(1)).strip(" -") if vm else None
    venue = venue[:1].upper() + venue[1:] if venue and len(venue) > 4 else None
    support = bool(SUPPORT.search(s))
    if not kind:
        kind = "meeting" if re.search(r"meeting", s, re.I) else "reunion" if re.search(r"réunion", s, re.I) \
            else "rencontre" if re.search(r"rencontre|échange|dialogue|questions|débat", s, re.I) \
            else "reunion" if GATHERING.search(s) and not VISIT.search(s) else "deplacement"
    label = {"meeting": "Meeting", "reunion": "Réunion publique", "rencontre": "Rencontre", "deplacement": "Déplacement"}[kind]
    if support:
        title = f"{label} de soutien à {c['name']} à {city}"
    elif kind == "deplacement":
        title = f"Déplacement de {c['name']} à {city}"
    else:
        title = f"{label} avec {c['name']} à {city}"
    note = (f"Déplacement annoncé par {item['source']} le {pub.strftime('%d/%m')} ; programme et ouverture au public à vérifier."
            if kind == "deplacement" else
            f"Annoncé par {item['source']} le {pub.strftime('%d/%m')}, pas encore sur un agenda officiel. Vérifiez auprès de l'organisateur.")
    return {
        "candidate_id": c["id"], "title": title, "type": kind,
        "date": d.isoformat(), "time": hour, "city": city, "venue": venue, "address": None,
        "speakers": [] if support else [c["name"]], "with_candidate": not support,
        "access": "a_verifier", "url": item["url"], "source": item["source"], "source_kind": "presse",
        "status": "a_confirmer", "status_note": note,
    }


def queries(c: dict) -> List[tuple]:
    n = c["name"]
    return [
        (bing, f'"{n}" meeting OR "réunion publique" OR "sera à" OR attendu OR "rendez-vous"'),
        (bing, f'"{n}" présidentielle déplacement'),
        (gnews, f'"{n}" (meeting OR "réunion publique" OR "sera à" OR attendu OR "rendez-vous" OR rencontre) when:14d'),
    ]


def run(candidates: List[dict], today: Optional[dt.date] = None) -> List[dict]:
    today = today or (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=1)).date()
    events, leads, seen = [], [], set()
    for c in candidates:
        n_ev = 0
        pool: List[dict] = []
        for fn, q in queries(c):
            try:
                items = fn(q)
            except Exception as e:
                print(f"  ! presse {c['id']} ({fn.__name__}) : {type(e).__name__}")
                continue
            for it in items:
                if it["url"] in seen:
                    continue
                seen.add(it["url"])
                pool.append(it)
                ev, lead = extract(it, c, today)
                if ev:
                    events.append(ev)
                    n_ev += 1
                elif lead:
                    leads.append(lead)
            time.sleep(0.4)
        # Une piste « date + ville » dont la ville apparaît ailleurs avec « meeting » / « réunion » : on la retient
        for lead in [l for l in leads if l["candidate_id"] == c["id"] and l["city"]]:
            city_n = norm(lead["city"])
            hit = next((it for it in pool if city_n in norm(it["title"] + " " + it["desc"]) and
                        re.search(r"meeting|réunion publique|réunion|rencontre", it["title"] + " " + it["desc"], re.I)
                        and surname_of(c) in norm(it["title"] + " " + it["desc"])), None)
            if hit:
                src = next(it for it in pool if it["url"] == lead["url"])
                kind = "meeting" if re.search(r"meeting", hit["title"] + hit["desc"], re.I) else "reunion"
                events.append(build(c, src, lead["text"], dt.date.fromisoformat(lead["date"]), lead["city"],
                                    src["pub"] or today, kind))
                leads.remove(lead)
                n_ev += 1
        # Un « déplacement » que d'autres articles qualifient de meeting / réunion publique
        for ev in [e for e in events if e["candidate_id"] == c["id"] and e["type"] == "deplacement"]:
            city_n = norm(ev["city"])
            for it in pool:
                txt = it["title"] + " " + it["desc"]
                if city_n in norm(txt) and surname_of(c) in norm(txt) and re.search(r"meeting|réunion publique", txt, re.I):
                    kind = "meeting" if re.search(r"meeting", txt, re.I) else "reunion"
                    ev.update({"type": kind, "title": f"{'Meeting' if kind == 'meeting' else 'Réunion publique'} avec {c['name']} à {ev['city']}",
                               "status_note": f"Annoncé par {ev['source']} ; « {it['title'][:90]} » ({it['source']}). "
                                              "Pas encore sur un agenda officiel, vérifiez auprès de l'organisateur."})
                    break
        print(f"-> presse {c['id']} : {n_ev} annonces")
    leads.sort(key=lambda x: (x["candidate_id"], x["date"]))
    LEADS_FILE.write_text(json.dumps({"generated": today.isoformat(), "leads": leads}, ensure_ascii=False, indent=1),
                          encoding="utf-8")
    print(f"-> presse : {len(events)} annonces exploitables, {len(leads)} pistes -> {LEADS_FILE.name}")
    return events


if __name__ == "__main__":  # test : python scraper/press.py [ids…]
    import sys

    cands = json.loads((Path(__file__).resolve().parent.parent / "site" / "data" / "candidates.json").read_text(encoding="utf-8"))
    if len(sys.argv) > 1:
        cands = [c for c in cands if c["id"] in sys.argv[1:]]
    for e in run(cands):
        print(" ", e["date"], e["time"], e["candidate_id"], "|", e["city"], "|", e["venue"], "|", e["title"], "|", e["source"])
