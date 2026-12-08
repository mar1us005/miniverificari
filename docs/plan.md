# MiniVerificări Agenți: plan complet (v2)

## Scop

O aplicație separată, instalată **doar local pe server**, folosită **numai prin RDP**. Preia **toată** funcționalitatea modulului de verificare agenți din MiniTN, fără să piardă nimic:

| Funcție din MiniTN | Unde e în codul actual | În aplicația nouă |
|---|---|---|
| Încărcare act de verificare (Ultra „Акт сверки”, Accent „Отчет по клиенту”) | `analyzer.parse_statement` | ✅ identic |
| Potrivire documente cu TN (potrivit / actualizare / de verificat / nou) + documente TN fără corespondent | `analyzer._match`, `analyze_statement` | ✅ identic |
| Compararea soldului inițial, a celui final și a celui proiectat după import | `summarize_documents`, `recompute_summary` | ✅ |
| Maparea produselor furnizorului la produsele TN (din istoric, manual, sugestii) + memorarea mapărilor pe bază și agent | `_mapping`, `saved_mappings`, `remember_mapping` | ✅ |
| Ciorne salvate automat, istoricul verificărilor, redeschiderea unei verificări | `runs`, `save_draft`, `run_record` | ✅ |
| **Adăugare produse noi** (propunere de cod și nume în stilul catalogului TN) | `product_defaults.py`, `/api/products/suggest` | ✅ |
| **Catalog TN**: vizualizare, editare și ștergere de produse și grupe (cu verificarea utilizării) | `catalog.py`, `tn_worker.catalog_mutate` | ✅ |
| **Înregistrare în TN**: recepții noi, completarea recepțiilor fără valoare, plăți USD prin Casa USD, produse create din import | `apply_run` → `tn_worker.apply` | ✅ cu backup `gbak` înainte, într-o singură tranzacție |
| Raport de import (ce s-a creat sau modificat, calea backupului) | `imports`, `import_result` | ✅ |
| Setări: alegerea bazei TN, preluare automată din `Tn.ini`, testarea conexiunii | `server_connections.py`, `tn_passwords.py` | ✅ |

**Ce NU intră** în aplicație, pentru că nu țin de verificarea agenților:
- inventarul și aplicația de telefon;
- e-Factura și 1C 7.7;
- accesul din rețea, invitațiile, clienții de pe PC-uri;
- certificatele HTTPS și CA-ul;
- tunelul Cloudflare;
- actualizările centrale semnate.

## Cum funcționează pe server

```
D:\MiniVerificari\
  MiniVerificari.exe          ← server local (Python 3.12, PyInstaller), ascultă DOAR pe 127.0.0.1:8770
  app\                        ← analyzer, catalog, product_defaults, tn_adapter, tn_worker,
                                tn_passwords, server_connections (doar partea TN)
  app\static\                 ← interfața de verificare + catalog (fără inventar/e-Factura/rețea)
  runtime\python32\           ← Python 32-bit pentru Firebird 2.5 (fbclient 32-bit)
  engine\fb25-x86\            ← fbclient.dll, gbak.exe (pentru backup)
  data\                       ← state.sqlite3, încărcări, backupuri, jurnal (NU se suprascrie la actualizare)
  config.json                 ← portul, conexiunea TN (parola Firebird stă doar aici, ACL doar pentru admini)
  Instaleaza.cmd  Porneste.cmd  Opreste.cmd  Actualizeaza.cmd  Dezinstaleaza.cmd
```

- **Acces**: o scurtătură pe desktop, „MiniVerificări”. Pornește serverul dacă nu rulează deja și deschide Microsoft Edge în modul aplicație (`msedge --app=http://127.0.0.1:8770`), care arată ca o fereastră separată, fără bara browserului. Nu se instalează niciun client și nu e nevoie de WebView2.
- **Fără rețea**:
  - serverul ascultă doar pe loopback, deci nu e nevoie de regulă de firewall sau de HTTPS;
  - se acceptă doar `Host` = `127.0.0.1` sau `localhost`;
  - fiecare cerere de modificare e protejată cu un token anti-CSRF, ca în varianta locală din MiniTN.
- **Pornirea**: sarcina programată `MiniVerificari` rulează la boot, ca SYSTEM. Astfel e o singură instanță, comună pentru toți utilizatorii RDP. Dacă nu vrei sarcină la boot, scurtătura o pornește la cerere.
- **Utilizatori**: aplicația cere o parolă locală, pentru că orice utilizator RDP de pe server poate deschide 127.0.0.1. Contul admin se creează la instalare, iar operatorii se adaugă din aplicație. Fiecare înregistrare în TN se jurnalizează cu utilizatorul care a făcut-o.
- **Baza TN**: în producție e folosită de serviciul Firebird, deci aplicația **nu** deschide fișierul în mod embedded. Se conectează la serviciu (`localhost/3050:D:\Tn\Data\TN.GDB`):
  - datele de acces se preiau din `Tn.ini` (procedura `GET_DBPASSWORD`, codul existent din `tn_passwords.py`);
  - înainte de salvare se testează atât citirea, cât și verificarea aliasului bazei.
- **Siguranța scrierilor** (păstrate integral din MiniTN):
  - în pasul de verificare se face doar citire;
  - înregistrarea pornește numai la apăsarea butonului „Înregistrează în TN”;
  - înainte de scriere se fac validarea și un backup `gbak` complet în `data\backups`;
  - totul intră într-o singură tranzacție, iar dacă apare o eroare nu se salvează nimic;
  - perioadele închise (`PROTECTTODATE`) sunt respectate;
  - documentele deja importate nu se pot dubla, datorită markerului de import pus în notă.

## Instalare prin RDP (o singură dată, ~5 minute)

1. Copiezi `MiniVerificari.zip` pe server prin RDP și îl extragi în `D:\MiniVerificari`.
2. Click dreapta pe `Instaleaza.cmd` → **Run as administrator**. Instalatorul:
   1. verifică dacă e Windows și dacă portul 8770 e liber pe 127.0.0.1;
   2. caută `D:\Tn\Tn.ini` (sau te întreabă unde e) și preia baza și contul Firebird;
   3. testează conexiunea și citirea (agenți, contracte, catalog). Dacă nu reușește, se oprește cu un mesaj clar;
   4. cere parola pentru contul admin al aplicației (se tastează doar în consolă);
   5. restrânge drepturile pe `data\` și `config.json` la Administratori și SYSTEM;
   6. creează sarcina `MiniVerificari` (SYSTEM, la boot) și o pornește;
   7. pune scurtătura „MiniVerificări” pe desktopul public, pentru toți utilizatorii;
   8. verifică `http://127.0.0.1:8770/api/health` și afișează „Instalare reușită”.
3. Deschizi scurtătura și te autentifici.

**Actualizare**:
1. `Opreste.cmd`;
2. extragi noua arhivă peste folder (`data\` și `config.json` nu fac parte din arhivă, deci rămân neatinse);
3. `Porneste.cmd`.

`Actualizeaza.cmd` face toți acești pași automat.

**Dezinstalare**: `Dezinstaleaza.cmd` șterge sarcina și scurtătura. `data\` rămâne pe disc, iar o ștergi doar dacă vrei.

## Etape de implementare

| # | Etapa | Ce fac | Verificare |
|---|---|---|---|
| 1 | **Sursă și decupare** | Pornesc de la sursa MiniTN 1.7.1 (`Desktop\Fundul Furnicii\Tn\miniapp`, care are teste). Copiez doar modulele de verificare și catalog într-un proiect nou și scot importurile de inventar, e-Factura, 1C și rețea. | Testele existente `test_analyzer`, `test_catalog*`, `test_product*` și cele pentru apply rulează fără erori |
| 2 | **Server local** | Pornesc de la `server.py` (deja e doar local). Îl adaptez astfel: conexiune la serviciul Firebird în loc de copia embedded, `config.json`, port 8770, autentificare locală (scrypt în SQLite), jurnal de audit pe utilizator. | Teste pentru autentificare, CSRF și Host |
| 3 | **Conexiune TN** | Refolosesc `server_connections` (doar partea TN) și `tn_passwords`: preluarea din `Tn.ini`, testul conexiunii, ecranul de setări. | Test pe copia `TN.GDB` de dezvoltare, servită prin Firebird |
| 4 | **Interfață** | Păstrez ecranul de verificare (`app.js`, `index.html`, CSS) și catalogul. Scot meniurile și panourile de inventar, e-Factura, rețea, administrare și conectare. Adaug ecranul de login și gestionarea operatorilor. | Flux complet în browser: încărcare → mapare → produs nou → ciornă → înregistrare |
| 5 | **Instalator** | Fac `MiniVerificari.exe` cu argumentele `--install`, `--uninstall`, `--create-user` și `--serve`, plus fișierele .cmd. Refolosesc logica de sarcină SYSTEM din `deployment_install.py`, fără firewall și fără CA. | Instalare și dezinstalare pe o mașină virtuală Windows Server 2022 |
| 6 | **Build** | PyInstaller pentru serverul pe 64 de biți + `runtime\python32` + `engine\fb25-x86`. Arhiva rezultată, `MiniVerificari-1.0.0.zip`, nu conține date, chei sau parole. | Scanare a arhivei pentru `.GDB`, `.sqlite3`, `.pem` și `config.json` |
| 7 | **Test complet pe o copie** | Pe o clonă a bazei TN: verificare Ultra și Accent, produs nou, recepție nouă, completare recepție, plată USD, re-import (fără dublare), eroare forțată (rollback), restaurare din backup. | Rezultatele se compară cu ce afișa MiniTN 1.7.1 pe aceleași fișiere |
| 8 | **Documentație** | `Citeste-ma.txt` în română: instalare, utilizare, actualizare, restaurare din backup. | — |

## Riscuri și ce trebuie verificat pe server

- **Contul Firebird**: trebuie să aibă drept de scriere pentru import. Se preia din `Tn.ini`, la fel ca în MiniTN, și se verifică la instalare.
- **TN deschis în paralel**: importul folosește o tranzacție `nowait`. Dacă un document e blocat de TN, importul se oprește fără să schimbe nimic și cere reîncercare.
- **Cele două aplicații în paralel**: MiniTN (portul 8766) poate rula în continuare. Nu se ating una pe alta, dar e bine ca importurile să nu se facă din ambele în același timp.
- **Date sensibile**: arhiva MiniTN-Server.zip primită conține chei private și date de producție. Aplicația nouă nu le copiază.

## De confirmat înainte de a începe

1. Pornire **automată la boot** (sarcină SYSTEM, recomandat) sau **doar la cerere** din scurtătură?
2. **Parolă în aplicație** (recomandat, dacă mai multe persoane intră pe server prin RDP) sau fără login?
3. Pot folosi **sursa din `Desktop\Fundul Furnicii\Tn\miniapp`** ca punct de plecare, cu testele ei? Și unde să creez proiectul nou (de exemplu `Desktop\MiniVerificari`)?
4. Calea pe server: `D:\MiniVerificari` și TN în `D:\Tn\Data\TN.GDB`, cu `Tn.ini` în `D:\Tn`. Sunt corecte?
