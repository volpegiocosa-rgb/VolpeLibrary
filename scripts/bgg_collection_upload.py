#!/usr/bin/env python3
"""Aggiunge in blocco i giochi del catalogo alla collezione BGG dell'utente.

A differenza di `bgg_lookup.py` (che legge da BGG usando la XML API2 con
token), questo script *scrive* sulla collezione BGG dell'utente. BGG non
espone una scrittura via XML API2/API1 affidabile: l'unico modo verificato
attualmente e' automatizzare il sito con un browser (Playwright), che e'
l'approccio usato da https://github.com/aabuhijleh/bgg-collection-updater
(a sua volta basato sul lavoro di @fenglisch), qui riportato in Python:

1. login su boardgamegeek.com con username/password;
2. lettura di `/collection/user/<utente>` per sapere quali bgg_id sono gia'
   in collezione (qualunque sia il loro stato: la pagina non filtra per
   "own"), cosi' da non ri-processare giochi gia' presenti;
3. per ogni bgg_id nuovo: apertura di `/boardgame/<id>`, click sul pulsante
   "Add To Collection", flag "own" nel pannello che si apre, salvataggio.

Con `--remove-missing` fa anche il percorso inverso: legge quali bgg_id sono
marcati "own" su BGG (`/collection/user/<utente>?own=1`), e per quelli non
piu' presenti nel catalogo (es. gioco eliminato dal registro) apre la scheda,
smarca la checkbox "own" e salva. Non rimuove l'elemento dalla collezione,
toglie solo il flag di possesso.

Uso:
    python3 scripts/bgg_collection_upload.py --dry-run
        # login, legge la collezione attuale e il catalogo, mostra cosa
        # verrebbe aggiunto, senza scrivere nulla su BGG.

    python3 scripts/bgg_collection_upload.py --limit 3
        # prova reale su pochi giochi, per verificare che il flusso funzioni.

    python3 scripts/bgg_collection_upload.py --all
        # aggiunge tutti i giochi del catalogo non ancora in collezione.
        # --all e' obbligatorio per un giro completo: senza --dry-run/--limit/--all
        # lo script si rifiuta di partire, per evitare di scrivere su tutta la
        # collezione per errore.

Le credenziali si leggono di default da `bgg_credentials.env` nella cartella
principale del progetto (righe `user: ...` / `password: ...`, gia' escluso da
git). In alternativa: `--username`/`--password`, oppure le variabili
d'ambiente BGG_USERNAME/BGG_PASSWORD.

NOTE:
- Il selettore del pulsante "Add To Collection" e la struttura della pagina
  collezione sono quelli attuali del sito (verificati ad agosto 2026): se BGG
  cambia il markup, questo script va aggiornato di conseguenza.
- Ogni aggiunta apre una pagina reale e klicca sull'interfaccia come farebbe
  una persona: e' quindi lento (delay con jitter tra un gioco e l'altro) per
  restare un pattern di richieste ragionevole verso BGG.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import requests

BASE_URL = "https://boardgamegeek.com"
LOGIN_URL = f"{BASE_URL}/login"

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CREDENTIALS_PATH = REPO_ROOT / "bgg_credentials.env"
DEFAULT_CATALOG_URL = "https://www.volpegiocosa.it/games-online/libreria/catalogo_bgg.json"
DEFAULT_LOCAL_CATALOG = REPO_ROOT / "output" / "catalogo_bgg.json"

DEFAULT_REQUEST_TIMEOUT = 15
DEFAULT_DELAY = 4.0  # secondi tra un gioco e l'altro, con jitter

BOARDGAME_ID_PATTERN = re.compile(r"/boardgame(?:expansion)?/(\d+)")
ADD_BUTTON_SELECTOR = "button[ng-disabled='colltoolbarctrl.loading']"
OWN_CHECKBOX_SELECTOR = "[ng-model='item.status.own']"
SAVE_BUTTON_SELECTOR = "[ng-disabled='editctrl.saving']"
# Un gioco gia' in collezione mostra un pulsante diverso ("In Collection", un
# dropdown) invece del pulsante "Add To Collection": va aperto (COLLECTION_DROPDOWN_SELECTOR)
# e poi va cliccata la matita di modifica (EDIT_BUTTON_SELECTOR) per arrivare allo
# stesso pannello con la checkbox "own" e il pulsante di salvataggio.
COLLECTION_DROPDOWN_SELECTOR = "#button-collection"
EDIT_BUTTON_SELECTOR = ".collection-dropdown-edit"
# Nel pannello di modifica la checkbox "own" compare due volte nel DOM (una nel
# mini-pannello a tendina, una nel form di modifica vero e proprio): va sempre
# cercata dentro questo fieldset per evitare ambiguita'.
OWN_CHECKBOX_IN_EDIT_FORM_SELECTOR = f"fieldset[name='collection-status'] {OWN_CHECKBOX_SELECTOR}"


def _log(msg: str) -> None:
    """Stampa su stderr con orario e flush immediato (log sempre in tempo reale, mai bufferizzato)."""
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", file=sys.stderr, flush=True)


class CollectionUploadError(Exception):
    """Errore generico nel flusso di caricamento della collezione."""


class BggLoginError(CollectionUploadError):
    """Login fallito: credenziali sbagliate o pagina di login cambiata."""


def _jitter(seconds: float, spread: float) -> float:
    return seconds + random.uniform(0, spread)


def read_credentials(path: Path) -> tuple[str, str]:
    """Legge user/password da un file `chiave: valore` (bgg_credentials.env)."""
    if not path.exists():
        raise CollectionUploadError(
            f"File credenziali non trovato: {path}. Creane uno con righe "
            "'user: ...' e 'password: ...', oppure usa --username/--password."
        )
    valori: dict[str, str] = {}
    for riga in path.read_text(encoding="utf-8").splitlines():
        riga = riga.strip()
        if not riga or ":" not in riga:
            continue
        chiave, _, valore = riga.partition(":")
        valori[chiave.strip().lower()] = valore.strip()
    try:
        return valori["user"], valori["password"]
    except KeyError as exc:
        raise CollectionUploadError(
            f"{path} deve contenere le righe 'user: ...' e 'password: ...'"
        ) from exc


def fetch_catalog(catalog_url: str | None, local_path: Path) -> list[dict]:
    """Scarica il catalogo pubblicato (default) o lo legge da file locale."""
    if catalog_url:
        response = requests.get(
            catalog_url,
            headers={"User-Agent": "VolpeGiocosa-CollectionUploader/1.0 (+https://volpegiocosa.it)"},
            timeout=DEFAULT_REQUEST_TIMEOUT,
        )
        response.raise_for_status()
        return response.json()
    if not local_path.exists():
        raise CollectionUploadError(f"Catalogo locale non trovato: {local_path}")
    with open(local_path, encoding="utf-8") as f:
        return json.load(f)


def catalog_bgg_ids(catalog: list[dict]) -> dict[int, str]:
    """Estrae {bgg_id: nome_gioco} dal catalogo, ignorando voci senza bgg_id valido.

    Un bgg_id puo' comparire piu' volte nel catalogo (piu' copie fisiche dello
    stesso gioco): su BGG la collezione e' comunque un solo elemento per id,
    quindi qui si deduplica.
    """
    risultato: dict[int, str] = {}
    for voce in catalog:
        bgg_id = voce.get("bgg_id")
        if not bgg_id:
            continue
        try:
            bgg_id_int = int(bgg_id)
        except (TypeError, ValueError):
            continue
        risultato.setdefault(bgg_id_int, voce.get("Gioco", str(bgg_id_int)))
    return risultato


def _dismiss_consent(page) -> None:
    """Chiude il banner cookie di Funding Choices, se presente.

    Il banner puo' ripresentarsi (o restare nel DOM, anche se non piu'
    visibile a schermo) su navigazioni diverse dal login, non solo la prima
    volta: intercetta i click nativi di Playwright su elementi sottostanti
    anche quando sembra invisibile, quindi va richiamato dopo ogni goto()
    prima di interagire con la pagina, non solo dopo il login.
    """
    consent = page.locator("button.fc-cta-consent")
    try:
        if consent.is_visible(timeout=3000):
            consent.click()
            page.wait_for_timeout(300)
    except Exception:
        pass


def create_session(username: str, password: str, headless: bool):
    """Apre il browser, effettua il login su BGG e restituisce (playwright, browser, page)."""
    from playwright.sync_api import sync_playwright

    playwright = sync_playwright().start()
    browser = playwright.chromium.launch(headless=headless)
    page = browser.new_page(
        user_agent="Mozilla/5.0 (X11; Linux x86_64) VolpeLibrary-CollectionUploader/1.0"
    )

    page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=30000)
    _dismiss_consent(page)

    page.locator("#inputUsername").fill(username)
    page.locator("#inputPassword").fill(password)
    page.locator(".btn-primary").click()

    try:
        page.wait_for_function(
            "document.title === 'BoardGameGeek | Gaming Unplugged Since 2000'",
            timeout=15000,
        )
    except Exception as exc:
        browser.close()
        playwright.stop()
        raise BggLoginError(
            "Login BGG fallito: verifica username e password in "
            f"{DEFAULT_CREDENTIALS_PATH.name} (pagina rimasta su: titolo diverso da atteso)."
        ) from exc

    return playwright, browser, page


def get_existing_collection_ids(page, username: str, own_only: bool = False) -> dict[int, str]:
    """Restituisce {bgg_id: nome} per la collezione dell'utente.

    Con `own_only=False` (default) qualunque stato (own, want, wishlist, ...):
    usato per non ri-processare giochi gia' presenti in collezione quando si
    aggiunge. Con `own_only=True` solo quelli marcati "own": usato per capire
    quali giochi posseduti su BGG non sono piu' nel catalogo (registro) e
    vanno quindi smarcati.
    """
    id_to_nome: dict[int, str] = {}
    url = f"{BASE_URL}/collection/user/{username}"
    if own_only:
        url += "?own=1"
    page.goto(url, wait_until="load", timeout=30000)
    _dismiss_consent(page)
    page.wait_for_timeout(5000)

    page_count = 1
    try:
        testo = page.locator(".geekpages a:last-child").first.text_content(timeout=5000)
        page_count = int((testo or "1").strip())
    except Exception:
        pass  # collezione vuota o su una sola pagina

    for i in range(1, page_count + 1):
        if i != 1:
            page.locator("[name='pageset']").first.fill(str(i))
            page.locator(".geekinput[type='submit']").first.click()
            page.wait_for_timeout(3000)

        links = page.locator('[id^="results_objectname"] a.primary')
        for j in range(links.count()):
            link = links.nth(j)
            href = link.get_attribute("href")
            if not href:
                continue
            match = BOARDGAME_ID_PATTERN.search(href)
            if match:
                id_to_nome[int(match.group(1))] = (link.text_content() or "").strip()

    return id_to_nome


def add_game_to_collection(page, bgg_id: int) -> str:
    """Apre la scheda del gioco, lo marca come posseduto e salva. Restituisce il titolo trovato."""
    page.goto(f"{BASE_URL}/boardgame/{bgg_id}", wait_until="load", timeout=30000)
    _dismiss_consent(page)

    page.locator(ADD_BUTTON_SELECTOR).first.wait_for(state="attached", timeout=10000)
    page.wait_for_timeout(2000)

    page.evaluate(
        """(sel) => {
            const btns = document.querySelectorAll(sel);
            for (const btn of btns) {
                if (btn.offsetParent !== null) {
                    btn.click();
                    return;
                }
            }
        }""",
        ADD_BUTTON_SELECTOR,
    )

    own_checkbox = page.locator(OWN_CHECKBOX_SELECTOR)
    own_checkbox.wait_for(state="visible", timeout=5000)
    own_checkbox.click()

    page.locator(SAVE_BUTTON_SELECTOR).click()
    page.wait_for_timeout(1000)

    return page.title().replace(" | BoardGameGeek", "").strip()


def _click_visible(page, selector: str) -> None:
    """Clicca il primo elemento visibile che corrisponde a `selector`.

    Il markup di BGG duplica spesso lo stesso pulsante per desktop/mobile
    (uno solo visibile a seconda del layout): un click nativo di Playwright su
    un selettore con piu' match fallisce (strict mode), quindi si usa
    querySelectorAll + offsetParent via JS, come per il pulsante "Add To
    Collection".
    """
    page.evaluate(
        """(sel) => {
            const els = document.querySelectorAll(sel);
            for (const el of els) {
                if (el.offsetParent !== null) {
                    el.click();
                    return;
                }
            }
        }""",
        selector,
    )


def unmark_owned(page, bgg_id: int) -> str:
    """Toglie il flag "own" da un gioco gia' in collezione. Restituisce il titolo trovato.

    Un gioco gia' in collezione mostra il pulsante "In Collection" invece di
    "Add To Collection": va aperto il suo dropdown, poi cliccata la matita di
    modifica per arrivare allo stesso pannello con la checkbox "own" (qui
    gia' spuntata) e il pulsante di salvataggio.
    """
    page.goto(f"{BASE_URL}/boardgame/{bgg_id}", wait_until="load", timeout=30000)
    _dismiss_consent(page)

    page.locator(COLLECTION_DROPDOWN_SELECTOR).first.wait_for(state="attached", timeout=10000)
    page.wait_for_timeout(2000)
    _click_visible(page, COLLECTION_DROPDOWN_SELECTOR)

    page.locator(EDIT_BUTTON_SELECTOR).first.wait_for(state="visible", timeout=5000)
    _click_visible(page, EDIT_BUTTON_SELECTOR)

    own_checkbox = page.locator(OWN_CHECKBOX_IN_EDIT_FORM_SELECTOR)
    own_checkbox.wait_for(state="visible", timeout=5000)
    if own_checkbox.is_checked():
        own_checkbox.click()

    page.locator(SAVE_BUTTON_SELECTOR).click()
    page.wait_for_timeout(1000)

    return page.title().replace(" | BoardGameGeek", "").strip()


@dataclass
class UploadReport:
    aggiunti: list[tuple[int, str]]
    gia_presenti: list[tuple[int, str]]
    falliti: list[tuple[int, str, str]]
    rimossi: list[tuple[int, str]]
    falliti_rimozione: list[tuple[int, str, str]]


def upload_collection(
    username: str,
    password: str,
    catalog: list[dict],
    delay: float = DEFAULT_DELAY,
    limit: int | None = None,
    dry_run: bool = False,
    headless: bool = True,
    remove_missing: bool = False,
) -> UploadReport:
    id_to_nome = catalog_bgg_ids(catalog)
    _log(f"Catalogo: {len(id_to_nome)} giochi con bgg_id valido.")

    playwright, browser, page = create_session(username, password, headless=headless)
    try:
        _log("Login OK. Leggo la collezione attuale su BGG...")
        esistenti = get_existing_collection_ids(page, username)
        _log(f"Collezione attuale: {len(esistenti)} giochi.")

        da_aggiungere = [
            (bgg_id, nome) for bgg_id, nome in id_to_nome.items() if bgg_id not in esistenti
        ]
        gia_presenti = [
            (bgg_id, nome) for bgg_id, nome in id_to_nome.items() if bgg_id in esistenti
        ]
        if limit is not None:
            da_aggiungere = da_aggiungere[:limit]

        _log(f"Da aggiungere: {len(da_aggiungere)}. Gia' in collezione: {len(gia_presenti)}.")

        da_rimuovere: list[tuple[int, str]] = []
        if remove_missing:
            _log("Leggo quali giochi sono marcati 'posseduto' su BGG...")
            posseduti = get_existing_collection_ids(page, username, own_only=True)
            _log(f"Marcati posseduto su BGG: {len(posseduti)} giochi.")
            da_rimuovere = [
                (bgg_id, nome) for bgg_id, nome in posseduti.items() if bgg_id not in id_to_nome
            ]
            if limit is not None:
                da_rimuovere = da_rimuovere[:limit]
            _log(f"Non piu' nel catalogo (da smarcare come posseduto): {len(da_rimuovere)}.")

        if dry_run:
            for bgg_id, nome in da_aggiungere:
                _log(f"  [dry-run] aggiungerei: {nome} (id {bgg_id})")
            for bgg_id, nome in da_rimuovere:
                _log(f"  [dry-run] smarcherei come posseduto: {nome} (id {bgg_id})")
            return UploadReport(
                aggiunti=[], gia_presenti=gia_presenti, falliti=[], rimossi=[], falliti_rimozione=[]
            )

        aggiunti: list[tuple[int, str]] = []
        falliti: list[tuple[int, str, str]] = []
        for i, (bgg_id, nome) in enumerate(da_aggiungere, start=1):
            _log(f"[{i}/{len(da_aggiungere)}] {nome} (id {bgg_id}) — apro la scheda e segno 'own'...")
            inizio = time.monotonic()
            try:
                titolo = add_game_to_collection(page, bgg_id)
                aggiunti.append((bgg_id, titolo or nome))
                _log(f"  -> aggiunto: {titolo or nome} ({time.monotonic() - inizio:.1f}s)")
            except Exception as exc:
                falliti.append((bgg_id, nome, str(exc)))
                _log(f"  -> FALLITO ({time.monotonic() - inizio:.1f}s): {exc}")

            if i < len(da_aggiungere):
                time.sleep(_jitter(delay, spread=delay * 0.5))

        rimossi: list[tuple[int, str]] = []
        falliti_rimozione: list[tuple[int, str, str]] = []
        for i, (bgg_id, nome) in enumerate(da_rimuovere, start=1):
            _log(f"[rimozione {i}/{len(da_rimuovere)}] {nome} (id {bgg_id}) — smarco 'own'...")
            inizio = time.monotonic()
            try:
                titolo = unmark_owned(page, bgg_id)
                rimossi.append((bgg_id, titolo or nome))
                _log(f"  -> smarcato: {titolo or nome} ({time.monotonic() - inizio:.1f}s)")
            except Exception as exc:
                falliti_rimozione.append((bgg_id, nome, str(exc)))
                _log(f"  -> FALLITO ({time.monotonic() - inizio:.1f}s): {exc}")

            if i < len(da_rimuovere):
                time.sleep(_jitter(delay, spread=delay * 0.5))

        return UploadReport(
            aggiunti=aggiunti,
            gia_presenti=gia_presenti,
            falliti=falliti,
            rimossi=rimossi,
            falliti_rimozione=falliti_rimozione,
        )
    finally:
        browser.close()
        playwright.stop()


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--credentials",
        type=Path,
        default=DEFAULT_CREDENTIALS_PATH,
        help=f"File con user/password BGG (default: {DEFAULT_CREDENTIALS_PATH})",
    )
    parser.add_argument("--username", default=None, help="Username BGG (sovrascrive il file credenziali)")
    parser.add_argument("--password", default=None, help="Password BGG (sovrascrive il file credenziali)")
    parser.add_argument(
        "--catalog-url",
        default=DEFAULT_CATALOG_URL,
        help=(
            "URL del catalogo da usare come fonte dei bgg_id "
            f"(default: {DEFAULT_CATALOG_URL}). Stringa vuota ('') per usare --catalog."
        ),
    )
    parser.add_argument(
        "--catalog",
        type=Path,
        default=DEFAULT_LOCAL_CATALOG,
        help=f"Catalogo locale, usato solo se --catalog-url e' vuoto (default: {DEFAULT_LOCAL_CATALOG})",
    )
    parser.add_argument("--delay", type=float, default=DEFAULT_DELAY, help="Secondi di pausa tra un gioco e l'altro (default: %(default)s)")
    parser.add_argument("--limit", type=int, default=None, help="Aggiunge solo i primi N giochi mancanti (utile per provare)")
    parser.add_argument(
        "--all",
        action="store_true",
        help="Necessario per confermare un giro completo (senza --limit) che scrive davvero su BGG",
    )
    parser.add_argument("--dry-run", action="store_true", help="Mostra cosa verrebbe aggiunto/rimosso senza scrivere nulla su BGG")
    parser.add_argument(
        "--remove-missing",
        action="store_true",
        help=(
            "Smarca come 'posseduto' su BGG i giochi marcati own che non sono piu' "
            "nel catalogo (es. eliminati dal registro). Non rimuove l'elemento dalla "
            "collezione, toglie solo il flag 'own'. Soggetto alle stesse regole di "
            "--dry-run/--limit/--all."
        ),
    )
    parser.add_argument("--no-headless", action="store_true", help="Mostra la finestra del browser (utile per debug)")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv if argv is not None else sys.argv[1:])

    if not args.dry_run and args.limit is None and not args.all:
        print(
            "Errore: senza --dry-run ne' --limit, questo scriverebbe su TUTTA la "
            "collezione BGG mancante. Passa --all per confermare un giro completo, "
            "oppure --limit N per una prova, oppure --dry-run per solo vedere cosa "
            "verrebbe aggiunto.",
            file=sys.stderr,
        )
        return 1

    username = args.username or os.environ.get("BGG_USERNAME")
    password = args.password or os.environ.get("BGG_PASSWORD")
    if not username or not password:
        try:
            cred_user, cred_pass = read_credentials(args.credentials)
        except CollectionUploadError as exc:
            print(f"Errore: {exc}", file=sys.stderr)
            return 1
        username = username or cred_user
        password = password or cred_pass

    try:
        catalog = fetch_catalog(args.catalog_url or None, args.catalog)
    except (CollectionUploadError, requests.RequestException, ValueError) as exc:
        print(f"Errore nel leggere il catalogo: {exc}", file=sys.stderr)
        return 1

    try:
        report = upload_collection(
            username=username,
            password=password,
            catalog=catalog,
            delay=args.delay,
            limit=args.limit,
            dry_run=args.dry_run,
            headless=not args.no_headless,
            remove_missing=args.remove_missing,
        )
    except CollectionUploadError as exc:
        print(f"Errore: {exc}", file=sys.stderr)
        return 1

    print("\nRiepilogo:", file=sys.stderr)
    print(f"  aggiunti: {len(report.aggiunti)}", file=sys.stderr)
    print(f"  gia' in collezione: {len(report.gia_presenti)}", file=sys.stderr)
    print(f"  falliti: {len(report.falliti)}", file=sys.stderr)
    if args.remove_missing:
        print(f"  smarcati come non posseduto: {len(report.rimossi)}", file=sys.stderr)
        print(f"  falliti (rimozione): {len(report.falliti_rimozione)}", file=sys.stderr)
    if report.falliti:
        print("Giochi falliti (aggiunta):", file=sys.stderr)
        for bgg_id, nome, errore in report.falliti:
            print(f"  - {nome} (id {bgg_id}): {errore}", file=sys.stderr)
    if report.falliti_rimozione:
        print("Giochi falliti (rimozione):", file=sys.stderr)
        for bgg_id, nome, errore in report.falliti_rimozione:
            print(f"  - {nome} (id {bgg_id}): {errore}", file=sys.stderr)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
