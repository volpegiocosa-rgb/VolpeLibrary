# Come aggiornare il catalogo e la collezione BGG

Guida rapida per il caso d'uso più comune: hai aggiunto, tolto o spostato un gioco nel registro (`legacy/Registro_giochi.xlsx`) e vuoi che il catalogo e la tua collezione su BoardGameGeek riflettano la modifica.

Sono **due passaggi separati**: prima aggiorni il catalogo (i dati presi da BGG per ogni gioco), poi aggiorni la tua collezione su BGG (il segno "posseggo questo gioco" sul sito).

Da fare sempre dalla cartella principale del progetto, con l'ambiente virtuale attivo:

```bash
source venv/bin/activate
```

## Passo 1 — Aggiorna il catalogo (`scripts/bgg_lookup.py`)

```bash
export BGG_API_TOKEN="il-tuo-token"   # se non è già impostato
python3 scripts/bgg_lookup.py --resume
```

Cosa fa:
- rilegge `legacy/Registro_giochi.xlsx` e confronta con l'ultimo catalogo pubblicato;
- i giochi **nuovi** vengono cercati su BGG e aggiunti;
- i giochi **eliminati** dal registro spariscono dal catalogo;
- i giochi **rinominati o spostati** vengono ri-cercati sotto la nuova voce;
- i giochi invariati **non** vengono ri-scaricati (veloce);
- scrive il risultato in `output/catalogo_bgg.json`.

Con un registro grande la prima volta può volerci molto (rate limit BGG); con `--resume` gli aggiornamenti successivi sono rapidi perché tocca solo le righe cambiate.

Per provare su poche righe prima di lanciare tutto: `--limit 5`.

## Passo 2 — Aggiorna la collezione su BGG (`scripts/bgg_collection_upload.py`)

Questo passaggio **scrive davvero** sul tuo account BGG (segna i giochi come posseduti), quindi vale la pena controllare prima cosa farebbe:

```bash
python3 scripts/bgg_collection_upload.py --dry-run
```

Mostra la lista dei giochi che verrebbero aggiunti, senza toccare nulla su BGG. Se il catalogo del Passo 1 non è ancora stato pubblicato online, punta al file locale con `--catalog-url "" --catalog output/catalogo_bgg.json`.

Se la lista è quella attesa, lancia il giro vero:

```bash
python3 scripts/bgg_collection_upload.py --all
```

`--all` è obbligatorio per un giro completo (senza `--dry-run`/`--limit`/`--all` lo script si rifiuta di partire, apposta per non scrivere per errore su tutta la collezione). Aggiunge solo i giochi **nuovi**: quelli già presenti nella tua collezione BGG vengono saltati automaticamente, quindi puoi rilanciarlo tranquillamente in qualsiasi momento (anche dopo un'interruzione) senza duplicare nulla.

Per provare su pochi giochi prima del giro completo: `--limit 3`.

### Se hai anche tolto un gioco dal registro

Il comando sopra aggiunge solo i giochi nuovi. Se hai **tolto** un gioco dal registro (venduto, regalato, ...), dopo il Passo 1 quel gioco sparisce dal catalogo ma su BGG resta marcato come posseduto finché non lo dici esplicitamente con `--remove-missing`:

```bash
python3 scripts/bgg_collection_upload.py --dry-run --remove-missing
```

mostra sia cosa verrebbe aggiunto sia cosa verrebbe smarcato come "non più posseduto", senza scrivere nulla. Se la lista torna, lancia il giro vero:

```bash
python3 scripts/bgg_collection_upload.py --all --remove-missing
```

Nota: smarca solo il flag "posseduto" (own) — non cancella il gioco dalla tua collezione BGG.

## Riepilogo in due comandi

Per il caso tipico "ho aggiunto/tolto un gioco al registro, voglio che compaia/sparisca ovunque":

```bash
source venv/bin/activate
python3 scripts/bgg_lookup.py --resume
python3 scripts/bgg_collection_upload.py --all --remove-missing
```

Per i dettagli di tutte le opzioni disponibili vedi `README.md`.
