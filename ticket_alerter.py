import os
import time
import hashlib
import logging
import random
import unicodedata
from typing import List, Tuple, Optional

import requests
from bs4 import BeautifulSoup
from dotenv import load_dotenv, find_dotenv

dotenv_path = find_dotenv(usecwd=True)
if not dotenv_path:
    dotenv_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ticket_alerter.env")
load_dotenv(dotenv_path, override=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)
logging.info(f"Laster .env fra: {dotenv_path if os.path.exists(dotenv_path) else 'IKKE FUNNET'}")

TARGET_URL = os.getenv("TARGET_URL", "https://www.google.com")
SEARCH_TERMS = [s.strip() for s in os.getenv("SEARCH_TERMS", "Søndag 7,kjøp").split(",") if s.strip()]
CHECK_INTERVAL = int(os.getenv("CHECK_INTERVAL", "300"))  # sekunder
ALERT_ON_PAGE_APPEAR = os.getenv("ALERT_ON_PAGE_APPEAR", "true").lower() == "true"

PUSHOVER_USER_KEY = os.getenv("PUSHOVER_USER_KEY") or ""
PUSHOVER_API_TOKEN = os.getenv("PUSHOVER_API_TOKEN") or ""

def _env_debug():
    logging.info(f"Pushover USER_KEY satt: {bool(PUSHOVER_USER_KEY)} (len={len(PUSHOVER_USER_KEY)})")
    logging.info(f"Pushover API_TOKEN satt: {bool(PUSHOVER_API_TOKEN)} (len={len(PUSHOVER_API_TOKEN)})")
_env_debug()

HEADERS = {
    "User-Agent": "CinemateketTicketWatcher/1.1 (+local push-only)"
}

STATE_FILE = ".cinemateket_alert_state"

def normalize_text(s: str) -> str:
    """Lowercase + NFKC + rydd spesialmellomrom (beholder æøå)."""
    s = unicodedata.normalize("NFKC", s or "")
    for ws in ("\u00A0", "\u2009", "\u202F"):
        s = s.replace(ws, " ")
    return s.lower().strip()

def fetch_html(url: str, retries: int = 3, timeout: int = 12) -> Tuple[Optional[str], Optional[int]]:
    """
    Returnerer (html, statuskode).
    - 404 -> (None, 404) uten exception (forventet)
    - Andre 4xx (unntatt 429) -> (None, kode)
    - Midlertidig feil -> retry, ellers (None, None)
    """
    last_exc = None
    for attempt in range(1, retries + 1):
        try:
            r = requests.get(url, headers=HEADERS, timeout=timeout, allow_redirects=True)
            sc = r.status_code
            if sc == 404:
                return None, 404
            if 400 <= sc < 500 and sc != 429:
                logging.info(f"HTTP {sc} – behandler som 'ingen innhold' nå.")
                return None, sc
            r.raise_for_status()
            return r.text, sc
        except requests.exceptions.HTTPError as e:
            last_exc = e
        except Exception as e:
            last_exc = e
        jitter = 1.5 * attempt
        logging.warning(f"Henting feilet (forsøk {attempt}/{retries}): {last_exc}. Nytt forsøk om ~{jitter:.1f}s")
        time.sleep(jitter)
    logging.info("Gir midlertidig opp å hente – prøver igjen ved neste intervall.")
    return None, None

def parse_page_for_text(html: str) -> str:
    soup = BeautifulSoup(html or "", "html.parser")
    texts = []
    for el in soup.find_all(string=True):
        txt = (el or "").strip()
        if txt:
            texts.append(txt)
    return "\n".join(texts)

def terms_found(page_text: str, terms: List[str]) -> List[str]:
    text_norm = normalize_text(page_text)
    hits = []
    for t in terms:
        if not t:
            continue
        if normalize_text(t) in text_norm:
            hits.append(t)
    return hits

def compute_state_hash(html: str) -> str:
    return hashlib.sha256((html or "").encode("utf-8", errors="ignore")).hexdigest()

def load_last_state():
    if not os.path.exists(STATE_FILE):
        return None, "", False, None
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            lines = [l.strip() for l in f.readlines()]
        last_hash = lines[0] if len(lines) > 0 else None
        last_hits = lines[1] if len(lines) > 1 else ""
        last_available = lines[2].lower() == "true" if len(lines) > 2 else False
        last_status = int(lines[3]) if len(lines) > 3 and lines[3].isdigit() else None
        return last_hash, last_hits, last_available, last_status
    except Exception:
        return None, "", False, None

def save_state(page_hash: Optional[str], hits_csv: str, available: bool, last_status: Optional[int]):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        f.write(f"{page_hash or ''}\n{hits_csv or ''}\n{str(available)}\n{str(last_status) if last_status is not None else ''}\n")

def notify_pushover(title: str, message: str, url: Optional[str] = None):
    if not (PUSHOVER_USER_KEY and PUSHOVER_API_TOKEN):
        logging.info("Pushover ikke konfigurert – hopper over.")
        return
    data = {
        "token": PUSHOVER_API_TOKEN,
        "user": PUSHOVER_USER_KEY,
        "title": title,
        "message": message,
        "url": url or "",
        "url_title": "Åpne siden"
    }
    try:
        r = requests.post("https://api.pushover.net/1/messages.json", data=data, timeout=10)
        r.raise_for_status()
        logging.info("Pushover sendt.")
    except Exception as e:
        logging.error(f"Pushover feilet: {e}")

# (valgfritt) kjapp self-test:
def pushover_selftest():
    notify_pushover("Pushover OK?", "Dette er en test fra Cinemateket push-only-skriptet.")

def main_loop():
    logging.info(f"Starter overvåking av: {TARGET_URL}")
    logging.info(f"Søkeuttrykk: {SEARCH_TERMS} | Intervall: {CHECK_INTERVAL}s | Varsle ved side-oppdukk: {ALERT_ON_PAGE_APPEAR}")

    last_hash, last_hits_csv, last_available, last_status = load_last_state()

    while True:
        try:
            html, status = fetch_html(TARGET_URL)

            if status == 404:
                if last_status != 404:
                    logging.info("Siden er 404 (ikke publisert ennå). Venter…")
                last_status = 404
                save_state(last_hash, last_hits_csv, False, last_status)

            elif status is None:
                logging.info("Kunne ikke hente side nå (midlertidig). Prøver igjen senere.")

            else:
                # side finnes (2xx/3xx)
                if last_status == 404 and ALERT_ON_PAGE_APPEAR:
                    notify_pushover("Cinemateket – siden er publisert",
                                    "Siden er nå tilgjengelig (ikke nødvendigvis billetter ennå).",
                                    url=TARGET_URL)

                page_text = parse_page_for_text(html or "")
                hits = terms_found(page_text, SEARCH_TERMS)
                available_now = len(hits) > 0
                page_hash = compute_state_hash(html or "")
                hits_csv = ",".join(hits)

                if page_hash != last_hash:
                    logging.info("Siden har endret seg.")

                if available_now and not last_available:
                    notify_pushover("Cinemateket – mulige billetter",
                                    f"Treff: {hits}",
                                    url=TARGET_URL)
                    logging.info("Tilgjengelighet oppdaget – push sendt.")
                elif available_now and last_available and hits_csv != (last_hits_csv or ""):
                    logging.info(f"Nye treff (fortsatt tilgjengelig): {hits}")

                # Oppdater state
                last_hash, last_hits_csv, last_available = page_hash, hits_csv or "", available_now
                last_status = status
                save_state(last_hash, last_hits_csv, last_available, last_status)

        except Exception as e:
            logging.error(f"Uventet feil (fortsetter): {e}")

        sleep_s = CHECK_INTERVAL + random.uniform(-5, 5)
        time.sleep(max(20, sleep_s))

if __name__ == "__main__":
    # pushover_selftest()  # <- fjern kommentaren for å sende en test push
    main_loop()
