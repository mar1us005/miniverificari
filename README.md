# MiniVerificări: reconcilierea automată a actelor de verificare cu furnizorii

> **Proiect demonstrativ.** Aplicația a fost construită pentru o firmă reală de distribuție IT. Baza de date,
> rapoartele furnizorilor, datele partenerilor, setările de conexiune și fișierele media au fost scoase.

Aplicație locală care citește actul de verificare (bilanțul reciproc) primit de la un furnizor în Excel, îl compară
cu documentele din programul de gestiune al firmei (o bază Firebird) și propune ce lipsește, ce diferă și ce trebuie
corectat. Ce dura ore de verificat rând cu rând se face în câteva minute, cu control complet înainte de orice scriere.

**Stack:** Python 3.12 · server HTTP propriu · Firebird 2.5 (`fdb`) · SQLite · xlrd / openpyxl · HTML/CSS/JavaScript · Microsoft Edge în mod aplicație

## Ce face

- **Citește rapoartele furnizorilor** (`.xls` / `.xlsx`, două formate diferite, în rusă) și extrage documentele,
  sumele și produsele.
- **Potrivește documentele** cu cele din baza firmei: existente, noi, de actualizat, de verificat și documente fără
  corespondent. Compară soldul inițial, soldul final și soldul proiectat după import.
- **Leagă produsele furnizorului** de nomenclatorul firmei: sugestii după denumire, istoric, alegere manuală.
  Legăturile se memorează pentru verificările următoare.
- **Creează produse noi** cu cod și denumire propuse în stilul catalogului existent și categorie propusă.
- **Gestionează nomenclatorul:** vizualizare, editare și ștergere de produse și grupe, doar dacă nu sunt folosite.
- **Înregistrează în baza de gestiune** recepțiile noi, completarea recepțiilor fără valoare și plățile în valută.

## Siguranța datelor

- Analiza doar citește. Scrierea pornește numai la confirmarea explicită a utilizatorului.
- Înainte de scriere: ecranul „Toate schimbările” (fiecare document, produsele lui, verificarea soldului) și o copie
  de siguranță completă a bazei (`gbak`).
- Totul se scrie într-o singură tranzacție: la eroare nu se modifică nimic.
- Documentele importate deja nu se dublează. Perioadele închise sunt respectate.
- După înregistrare, soldul este recitit din bază și comparat din nou cu raportul furnizorului.
- Serverul ascultă doar pe `127.0.0.1`, acceptă doar `Host` local și protejează fiecare cerere de modificare cu token.

## În cifre

- ~6.200 de rânduri Python și JavaScript
- **137 de teste** automate (unittest / pytest)

## Structura

| Fișier / dosar | Rol |
|---|---|
| `app/analyzer.py` | citirea rapoartelor și potrivirea documentelor |
| `app/catalog.py`, `app/product_defaults.py` | nomenclatorul și propunerile pentru produse noi |
| `app/tn_adapter.py`, `app/tn_worker.py` | citirea și scrierea în baza Firebird, cu backup și tranzacție |
| `app/server.py`, `app/server_connections.py` | serverul local și setările de conexiune |
| `app/report_export.py` | exportul verificării în Excel |
| `app/static/` | interfața |
| `tools/build_package.py` | pachetul de instalare (fără baze, date sau parole) |
| `docs/plan.md` | planul aplicației |

## Rulare

Aplicația e făcută pentru Windows, lângă baza Firebird a programului de gestiune: `Instaleaza.cmd` creează scurtătura,
`MiniVerificari.cmd` o pornește, `Opreste.cmd` o oprește. Detalii în [Citeste-ma.txt](Citeste-ma.txt).

Testele:

```bash
pip install fdb xlrd openpyxl pytest
cd app
python -m pytest -q tests
```

Testele de integrare au nevoie de o bază Firebird de test, de date de analiză și de Windows, care nu fac parte din
această copie. Când lipsesc, sunt sărite automat, cu motivul afișat (`tests/conftest.py`).

**Ce lipsește intenționat:** preluarea automată a parolei din `Tn.ini` folosește formatul proprietar al
producătorului programului de gestiune și nu este publicată (`app/tn_passwords.py` e doar un înlocuitor). Conexiunea
la bază se completează manual, din ecranul „Conexiunea la baza TN”.

## Cum am lucrat

Am pornit de la o problemă reală: verificarea manuală a soldurilor cu furnizorii lua mult timp și producea erori.
Am descris procesul, am stabilit regulile de potrivire și de siguranță și am construit aplicația cu ajutorul
instrumentelor AI (Claude Code, Cursor, Codex), verificând și corectând codul și acoperindu-l cu teste.

---

**English summary:** MiniVerificari is a local Python tool that reconciles supplier statements (Excel) against a
Firebird-based ERP database: document matching, balance checks, product mapping with memory, new product
suggestions and safe write-back (full backup, single transaction, idempotent imports, re-verification).
Sanitized showcase copy: database, supplier reports and partner data were removed.

Autor: **Dicusară Marius**
