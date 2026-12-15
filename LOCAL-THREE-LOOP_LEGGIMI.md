# three-loop locale con Kowalski — sintesi del lavoro e guida operativa

Documento scritto il 2026-12-13, aggiornato il 2026-12-15 (passo esplorativo). Controller revision di riferimento: `2.19-exploration`.
Versione inglese: [LOCAL-THREE-LOOP_README.md](LOCAL-THREE-LOOP_README.md) (stesso contenuto; in caso di differenze fa fede questa versione italiana).
Autore dei contenuti sperimentali: sessioni di lavoro sul Mac (64 GiB, oMLX + Qwen4-35B-A3B-4bit, Headroom, Claude CLI ristretto).
Non sostituisce il [README principale](README.md) (installazione, profili, oMLX, Headroom) né
[QWEN4-VALIDATION-CHANGES.md](QWEN4-VALIDATION-CHANGES.md) (elenco tecnico delle modifiche); li integra.

Indice

1. [Cos'è e come è integrato](#1-cosè-e-come-è-integrato)
2. [Cronologia: versioni, esperimenti, risultati](#2-cronologia-versioni-esperimenti-risultati)
3. [Cosa è stato implementato (chiavi e default)](#3-cosa-è-stato-implementato-chiavi-e-default)
4. [Test](#4-test)
5. [Errori incontrati e fix](#5-errori-incontrati-e-fix)
6. [Stato attuale e limiti noti](#6-stato-attuale-e-limiti-noti)
7. [Guida 1 — Scrivere le specifiche per un progetto da zero](#7-guida-1--scrivere-le-specifiche-per-un-progetto-da-zero)
8. [Guida 2 — Lanciare three-loop in locale su un progetto nuovo](#8-guida-2--lanciare-three-loop-in-locale-su-un-progetto-nuovo)
9. [Guida 3 — Continuare l'esecuzione dopo un errore](#9-guida-3--continuare-lesecuzione-dopo-un-errore)
10. [Appendice: mappa dei file e comandi utili](#10-appendice-mappa-dei-file-e-comandi-utili)

---

## 1. Cos'è e come è integrato

three-loop è un motore a milestone ordinate in cui un modello **locale** scrive il codice e un **verificatore
indipendente** decide se è accettabile. Tre cicli:

| Ciclo | Chi | Cosa fa |
|---|---|---|
| **L1** (coding) | Claude CLI ristretto (`Read, Write, Edit, Glob, Grep`; niente Bash/rete) che parla col modello locale tramite il gateway Kowalski | Modifica i file del workspace. Ogni tentativo è una conversazione nuova con un tetto di turni. |
| **L2** (verifica/controllo) | `llmstack/three_loop/engine.py` | Esegue i test nascosti su una copia usa-e-getta, tiene il checkpoint migliore, fa rollback se una modifica peggiora, decide retry / cambio strategia / escalation. |
| **L3** (memoria) | `llmstack/three_loop/memory.py` | Dopo una milestone accettata il modello "sogna" lezioni brevi; uno schema review e un controllo contro l'intera SPEC le filtrano; solo se passano entrano nei prompt successivi. |

Catena di trasporto nativa: `Claude CLI → gateway Kowalski → Headroom (compressione) → guardia privata → relay host → oMLX`.
Nessun fallback cloud.

**Principi di governance (fail-closed, non negoziabili):**

- L'accettazione viene **solo** dal verificatore indipendente (più il gate visivo nel runner, per Spark). Nulla di "appreso"
  o "portato" rilassa l'accettazione (eccezione esplicita e opt-in: il *technical debt*, §3.3).
- Input congelati: SPEC, test, config, seed, limiti e inventari hash; `governance.jsonl` a catena di hash; ledger e budget
  nativo durevoli; **nessun replay automatico** di una richiesta nativa incerta.
- Il testo scritto dal modello non entra in un prompt successivo se non ha passato la pipeline di memoria
  (dream → schema review → controllo spec completa → adozione fail-closed). Nei prompt entrano solo fatti osservati dal controller.

Due modi di eseguirlo (dettagli in §8):

| Modo | Comando | Quando usarlo |
|---|---|---|
| **B. Batch generico** | `bin/three_loop_batch.bash init/start/resume/status/doctor/discover/docker` | **Il percorso consigliato** per qualsiasi progetto con `threeloop.json` (profilo `project`) e per la validazione Spark (profilo `spark`). Round di recupero, ripartenza dal miglior checkpoint, riprese tra batch, libreria L3, debito tecnico, metriche. Backend `local` (venv, senza Docker) o `docker`. |
| **A. Nativo** | `bin/kowalski.bash three-loop check/run/status/resume` | Una sessione gestita Kowalski, un run, controllo manuale. |

Struttura delle cartelle (vedi anche `runs/spark-staged-…/LAYOUT.md`):

| Dove | Cosa |
|---|---|
| `~/local-llm-workspace` | Kowalski originale (non toccato). |
| `~/LocalAI/kowalski-unified` | **L'unica versione di lavoro** del codice (git, branch main). |
| `~/LocalAI/runs/spark-staged-20261129T214829Z` | Script, piani, fixture, `work/<batch>/…` con le **copie congelate** del codice e le prove. Non è sorgente di verità. |

### 1.1 Flussi e backend: cosa funziona con cosa

Kowalski ha due **flussi**, scelti da un solo campo di `llmstack_config.json`, e più **backend** (il `type` di un modello). Il three-loop appartiene solo al flusso nuovo.

**Flussi**

| | **Flusso gestito** (nuovo) | **Flusso legacy** (vecchio) |
|---|---|---|
| Scelto da | `"schema_version": 2` e `"runtime_mode": "managed_local"` in `llmstack_config.json` | una config **senza** `runtime_mode: managed_local` |
| Punti d'ingresso | `bash bin/launch_kowalski.bash` (avvia sessione + dashboard); `bash bin/kowalski.bash <comando>` (come `llmstack <comando>`) | `llmstack serve / proxy / interactive / run` |
| Catena | Claude CLI → gateway Kowalski (adattatore Anthropic↔OpenAI integrato, conteggio token nativo, proprietà della sessione) → Headroom opzionale → guard privato → backend | Claude Code → **CCR** (`ccr`, Claude Code Router) → Headroom `:8789` → backend avviato da Kowalski |
| CCR | non usato (lo sostituisce il gateway) | necessario (`npm i -g @musistudio/claude-code-router`; la config viene scritta in `~/.claude-code-router/config.json`) |
| Comandi | `run`/`serve`, `interactive`/`claude`, `loop`, `workflow`, `direct`, `three-loop`, `probe`, `chat`, `eval`, `dashboard`, `doctor`, `status`, `stop`, `cleanup-stale`, `profile`, `component`, `reasoning`, `model` | `serve`, `proxy`, `interactive`, `run`, `dashboard`, `doctor`, `model`, … |
| three-loop | **sì** (comando `three-loop` e runner batch) | **no** |
| Installazione | [README](README.md) principale | [INSTALL.md](INSTALL.md) |

Il flusso gestito **non** è solo per il three-loop: le sessioni `interactive`/`claude`, `loop`, `workflow`, `direct`, `probe`, `chat` ed `eval` passano dallo stesso gateway.
Il three-loop è un comando in più sopra di esso.

**Backend**

| `type` | Chi avvia il server | Flusso gestito | Flusso legacy | three-loop |
|---|---|---|---|---|
| `omlx` | **nessuno in Kowalski**: oMLX è un servizio esterno che avvii tu (Kowalski si aggancia per PID + create time e non lo avvia, riavvia o ferma mai) | sì | **no** (il validatore legacy non accetta il tipo; l'adattatore non sa costruire un comando di avvio; il provider CCR non ha la chiave Bearer) | sì — l'unico backend usato dal vivo (Qwen3.6 e Qwen4) |
| `dflash`, `mlx`, `turboquant` | Kowalski avvia il server MLX | accettati dalla config gestita | sì | modo nativo: ammessi dal codice, **non provati** con il three-loop |
| `mlx_packed` (Bonsai), `llamacpp_iq2` (llama-server) | Kowalski avvia il server | accettati dalla config gestita | accettati dal validatore legacy | modo nativo: ammessi dal codice, **non provati** con il three-loop |

Modi del three-loop e backend (dettagli in §8):

| Modo three-loop | Backend | Flusso |
|---|---|---|
| **A. Nativo** (`bash bin/kowalski.bash three-loop check/run/status/resume`) | nessun controllo di `type` nel codice (engine e runner non dipendono dal backend); verificato dal vivo **solo con oMLX** | gestito |
| **B. Batch generico** (`bin/three_loop_batch.bash …`) | **solo oMLX**: il runner richiede `backend == omlx` con proprietà esterna, un `api_model` e un file chiave API | gestito (processo worker proprio; backend di esecuzione `docker` o `local`, §8.3–8.4) |

Attenzione ai due significati di "backend" in questa guida: il *backend del modello* qui sopra (oMLX, MLX, llama.cpp, …) e il *backend di esecuzione* del runner batch
(`docker` o `local`: dove girano Claude CLI e verificatore). Il backend di esecuzione non cambia quello del modello.

**Come usarli**

- **oMLX + three-loop (ciò che documenta questa guida)**: avvia oMLX tu, poi usa il modo B (§8) o il modo A (§8.9). Seleziona il modello oMLX con
  `bash bin/kowalski.bash profile use omlx-64g --apply` (README principale, "Complete profiles and component switches") a sessione ferma.
- **Backend avviati da Kowalski (`dflash`, `mlx`, `turboquant`, `mlx_packed`, `llamacpp_iq2`) nel flusso gestito**: scegli il modello in `llmstack_config.json` (`active_model`) o con
  `bash bin/kowalski.bash model use <nome>`, avvia con `bash bin/launch_kowalski.bash`, poi `bash bin/kowalski.bash interactive` / `loop` / `workflow`. Passare da/verso oMLX richiede
  un profilo completo salvato (`profile save/use`), così le impostazioni oMLX non "trapelano" nell'altro backend.
- **Flusso legacy (CCR)**: tieni una config senza `runtime_mode: managed_local` e segui [INSTALL.md](INSTALL.md) (`llmstack model use`, `serve`, `interactive`, `run`). Lì funzionano solo i tipi
  di modello legacy; oMLX e three-loop non sono disponibili. Non mescolarli: una config con `runtime_mode: managed_local` passa sempre dal flusso gestito, anche per `llmstack serve`.
- **Headroom** è opzionale in entrambi i flussi, ma il flusso gestito lo avvia da sé (`headroom.executable` nel profilo, con le funzioni CCR di recupero di Headroom disattivate, vedi il
  README principale) mentre il legacy lo esegue come processo separato su `:8789`.

---

## 2. Cronologia: versioni, esperimenti, risultati

### 2.1 Versioni del controller

| Revision | Contenuto |
|---|---|
| base v3 (paired validation) | Wordfreq + Spark M1–M6 su Qwen3.6 e Qwen4, 12 turni, contesto 49152. |
| `2.12-loop-lifecycle` | Adattamenti Qwen4: piano a modello singolo, riuso di Wordfreq già accettato (`reuse_wordfreq`), round di recupero (`max_rounds`), seed dal miglior prodotto tra round e tra batch (`resume_from`), contesto 65536 con 8192 di output, thinking on/off con budget, **solo il ragionamento dell'ultimo turno** reinviato, un solo retry su risposta vuota, controllo Docker, `.DS_Store` ignorato, pulizia relay dopo errore di avvio, profilo visivo `qwen4-installed-current-v1` e booleani flessibili (`true/yes/1`, `false/no/0/null`). |
| `2.13-l3-carry` | Sette modifiche C1–C7 (§3.1): libreria L3 cross-run, failure learning, seed dal best checkpoint, digest tra tentativi + indice dei simboli, fix L2 (`repeat_limit`, `strategy_switches`, tentativi senza edit), manopole di budget (`max_turns` 12–60, `read_lines`), metriche + summarizer. |
| `2.14-technical-debt` | Debito tecnico opzionale (§3.3) + correzioni di ripresa (chained resume, helper congelati, checkpoint con debito ereditato). |
| `2.15-work-item-rotation` | Rotazione dei work item, lezioni "oneste" (tool-aware), failure learning saltato se nessun edit, workspace embedded (sperimentale) e gestione di `invalid_tool_call` di oMLX (§3.4). |
| `2.16-generic-batch` | Il runner a batch diventa generico: profilo `project` (qualsiasi `threeloop.json`), backend di esecuzione `docker` o `local` (venv, senza container né relay), CLI `bin/three_loop_batch.bash` nel repository (init/start/resume/status/doctor/discover/docker), esempio `micro-textkit`, Dockerfile template (§3.5). |
| `2.17-debt-classes` | `debt.allow_classes` opzionale (§3.3): un piano può far diventare debito tecnico anche i criteri di classe `quality` e/o `real-play`. Spento di default (prompt, digest e comportamento identici). Include le correzioni emerse dalle prime esecuzioni dal vivo della 2.16 (approvazioni nella config generata, controllo della versione di Claude in `doctor`, metriche) e la classificazione dei campi di ragionamento in `protocol.py`. |
| `2.18-visual-retries` | Le risposte visive malformate sono sempre registrate (testo grezzo limitato + hash) e l'aggregato mostra l'errore vero; chiave di piano `visual_retries` (0–3, spark, predefinito 0) ripete la stessa richiesta quando una risposta *completa* non è un verdetto valido. Vedi §3.6. |
| `2.19-exploration` | `progress.explore_after` opzionale (piano `engine_options.explore_after`, CLI `--explore-after`): dopo N tentativi in stallo un candidato che guadagna almeno quanto perde, nella milestone corrente, diventa la nuova base. Vedi §3.7. |

### 2.2 Storia dei batch Qwen4 (cartella `work/qwen4-offline-NN`)

| Batch | Esito | Nota |
|---|---|---|
| 05 | Wordfreq 15/15 accettato | Riusato da tutti i batch successivi (`--reuse-wordfreq qwen4-offline-05`). |
| 13, 14 | M1 ok, M2 fallito | |
| 16 | M1: gate visivo rifiutato | Tutti i test passavano ma il renderer non veniva mai chiamato (schermata vuota). |
| 17 | bloccato in M2 | Limite di tempo / sessione incerta. |
| 18–20 | bloccati all'avvio | Docker giù dopo il riavvio; porta 8766 occupata da un relay orfano. |
| 21 | M1, M2 ok; M3 fallito (35/41) | Con round di recupero; base per le riprese successive. |
| 22 | annullato | Riavvio di oMLX. |
| 23 | M3 41/41 ok; **M4 51/52** (AC-4.7) fallito dopo 3 round | Prima prova con 2.13 (libreria L3 caricata dal batch 21). |
| 24, 25 | bloccati | Bug "Acceptance inputs do not match the frozen job" (ripresa di una ripresa). |
| 26 | M4 ancora 51/52, 0 edit in 41 turni; bloccato nel round 3 | Richiesta nativa non terminata → sessione incerta. |
| 27, 28 | bloccati | `verify_previous() takes 2 positional arguments but 3 were given` (helper congelato pre-2.14). |
| **29** | **M4 chiuso come `accepted_with_debt`** (AC-4.7 aperto); M5 53→59/64; round 3 bloccato | Primo uso reale del debito. Blocco: probe del tool-gate → Headroom 422. |
| 30 | M5 bloccato a 59/64 | Tutti i tentativi sullo stesso work item (`speeds-overdrive`, AC-5.10). |
| **31** | M5 **60/64** (AC-5.12 risolto con la rotazione); bloccato al tentativo 8 | Primo `invalid_tool_call` di oMLX in tutti i log. |

| **32** | **M5 chiuso come `accepted_with_debt`** (62/64, aperti: AC-4.7 ereditato + AC-5.10); **M6 raggiunto: 81/84**, `bounded_failure` dopo 5 round | Controller 2.15, 8,3 h. Primo batch a raggiungere M6. Vedi §2.3. |
| micro-01…03 | batch generico sul micro progetto `textkit` (backend `local`): 01 e 02 fermi subito, **03 `completed` 12/12 in un round** | Due bug di integrazione trovati e corretti (§5 righe 19, 20), vedi §8.10. |

Criteri aperti dopo il batch 32: AC-4.7 (debito di M4), AC-5.10 (debito di M5) e AC-6.14 (M6, classe `quality`, quindi non ammesso come debito).

### 2.3 Batch 32 nel dettaglio (Spark, Qwen4, 2.15)

| Stage | Round (miglior checkpoint) | Esito |
|---|---|---|
| M1–M3 | riusati dai batch 21 e 23 | accettati (12, 24, 41 test) |
| M4 | riusato dal batch 29 | `accepted_with_debt`, AC-4.7 aperto |
| M5 | r1 60/64 (3 tentativi, 0 modifiche) → r2 62/64 (6 tentativi, 6 modifiche) → r3 62/64 (3 tentativi, 0 modifiche) | **`accepted_with_debt`**: lo stesso insieme di test falliti (AC-5.10) a fine di due round consecutivi, classe `rules`; AC-4.7 ereditato |
| M6 | r1 66→74 (8 tentativi) → r2 76 → r3 81 (8 tentativi) → r4 81 → r5 81, gli ultimi due chiusi con `turn_budget_no_edits` | **`bounded_failure`**: 81/84; falliscono AC-4.7 e AC-5.10 (debiti ammessi) e **AC-6.14** |

Cosa mostra l'analisi:

- Rotazione e seed dal miglior checkpoint funzionano: M5 è passato da 60 a 62 e M6 da 66 a 81 tra i round, e il meccanismo del debito ha chiuso M5 esattamente come progettato.
- **M6 si è fermato su un solo criterio nuovo, AC-6.14** (test di soak `[quality]`: 20.000 tick di input casuale con gli invarianti N4). La classe `quality` è nell'elenco dei non ammessi come debito (§3.3):
  il controller ha quindi rifiutato correttamente di portarlo come debito e il batch è finito `bounded_failure` pur con un solo criterio mancante.
- Il messaggio d'errore era informativo (`bitsRemaining 0 vs 200` al tick 2001, livello 1, subito dopo che il test chiama `debug.eatBits(240)` al tick 2000), ma i round 4 e 5 non hanno fatto
  **nessuna modifica** (70 e 51 letture, 0 modifiche): il modello legge il codice ma non formula una correzione. Sia AC-5.10 sia AC-6.14 riguardano la contabilità di `bitsRemaining`; se abbiano una causa comune non è stato verificato.
- Costo: il solo M6 ha richiesto cinque round (≈4,4 h); l'intero batch 8,3 h.
- È emerso un artefatto delle metriche: `failure_classes` risultava `regression` per ogni tentativo di M5/M6, perché un criterio fallito di una milestone precedente (il debito ereditato AC-4.7)
  era contato come regressione. Corretto (§5 riga 21); non ha mai influito sull'accettazione, che già ammetteva il debito ereditato.

---

## 3. Cosa è stato implementato (chiavi e default)

Tutte le opzioni sono **opzionali e assenti di default**: con tutte spente prompt e digest congelati sono identici alla
versione precedente (`tests/three_loop/test_golden_2_12.py`).

### 3.1 Versione 2.13 (C1–C7)

| # | Funzione | Dove |
|---|---|---|
| C1 | **Libreria L3 cross-run** append-only (`<lib>/<famiglia>/<modello>/vNNNN-<sha12>/`, `index.jsonl` a catena di hash). Seed per ogni stage; promozione di ciò che il run adotta. | `three_loop/l3_library.py`, runner |
| C2 | **Failure learning**: un "dream" su una milestone andata in escalation (stagnazione, budget tentativi, nessun edit); registrato in `state.memory.failure_learning`, mai in `log`. | `engine.py`, `memory.py` |
| C3 | **Seed dal best checkpoint** nei round di retry (`round_seed: best_checkpoint`) con ricontrollo di digest evidenza, hash dell'albero e assenza di regressioni. | runner |
| C4 | **Digest del tentativo precedente** (solo fatti osservati: stop, turni, tool, file letti/scritti, diffstat, tenuto/scartato, delta del verificatore) e **indice dei simboli** nella mappa del workspace. | `engine.py`, `prompts.py` |
| C5 | **Fix L2**: `progress.repeat_limit` e `strategy_switches` ora rispettati (prima il motore usava 2 fisso); i tentativi troncati dal tetto di turni senza edit sono distinti (`turn_budget_no_edits`). | `engine.py` |
| C6 | Manopole: `max_turns` 12–60, `read_lines` 10–400. | runner, `managed_config.py` |
| C7 | Metriche per stage in `result.json` e `summarize_three_loop_runs.py` (sola lettura). | `run_metrics.py`, `tools/summarize_three_loop_runs.py` |

Chiavi di `threeloop.json` introdotte (tutte assenti di default):

| Chiave | Significato |
|---|---|
| `progress.noop_limit` (default engine 2) | Tentativi consecutivi senza edit prima di escalation `turn_budget_no_edits`. |
| `memory.seed_store`, `seed_gate`, `seed_version`, `recheck_seed` | Store di memoria portato da fuori; `seed_gate` ∈ `accepted`/`failed_round` decide l'intestazione mostrata al modello; `recheck_seed` (true se c'è un seed) lo ricontrolla contro la SPEC. |
| `memory.learn_from_failures` | Failure learning (C2). |
| `agent.attempt_digest`, `agent.symbol_index` | C4. |

Chiavi del **piano batch** (solo modo B):
`l3_carry` (false), `l3_library` (`<root>/l3-library`), `round_seed` (`predecessor`, alias `fresh`; `best_checkpoint`, alias `best`),
`max_turns`, `read_lines` (40), `max_rounds` (1–5), `resume_from`, `reuse_wordfreq`, `prompt_aids`, `engine_options` (scrive le chiavi sopra in ogni `threeloop.json`).

### 3.2 Gestione dei round e delle riprese (runner)

- Un stage fallito si ritenta come **round nuovo** (job nuovo, mai un replay) fino a `max_rounds`.
- `resume_from` ricontrolla **tutti** gli stage accettati dal batch precedente con le *loro* prove congelate (anche catene di riprese:
  ogni stage è verificato dal batch che lo ha prodotto) e riparte dal miglior checkpoint del primo stage fallito, anche se il batch
  si è fermato (`blocked`) prima di registrarne la riga: usa i round registrati in `recovery` **e il round che era in corso**
  (`last_stage`), sempre con controllo di hash.

### 3.3 Technical debt (2.14, opt-in)

Chiave del piano `debt`: assente/`false` = spento; `true` o un oggetto = acceso.

| Soglia (oggetto) | Default | Significato |
|---|---|---|
| `max_per_stage` (1–5) | 2 | Criteri **nuovi** che uno stage può aprire come debito. |
| `max_total` (1–10, ≥ `max_per_stage`) | 3 | Criteri aperti insieme (nuovi + ereditati). |
| `min_stage` (`M1`–`M6`) | `M3` | Primo stage che può portare debito. |
| `allow_classes` (2.17: lista tra `quality`, `real-play`) | `[]` | Classi che, oltre a quelle già ammesse, possono diventare debito. Si possono nominare solo queste due: `visual`, `hook-contract` e `dom` **non** sono mai derogabili (elencarle, o qualsiasi altro nome, viene rifiutato alla validazione del piano). |

Condizioni (tutte): il job dello stage è andato in escalation per stagnazione / budget tentativi / nessun edit; gli stage precedenti
sono accettati; i criteri nuovi sono dello stage e non di classe `visual`, `hook-contract`, `dom`, `quality`, `real-play`; **lo stesso
insieme di test falliti compare alla fine di 2 round consecutivi** (serve `max_rounds ≥ 2`, la prova è riletta dal disco);
poi il **gate visivo** gira come sempre (un rifiuto è un round fallito, mai debito).

**`allow_classes` (2.17).** Per impostazione predefinita le classi `visual`, `hook-contract`, `dom`, `quality` e `real-play` sono rifiutate per il *nuovo* debito. Un piano può abilitare `quality` e `real-play` (mai le altre tre). Ogni altra regola qui sopra resta invariata. La scelta fa parte del piano congelato: l'accettazione ri-deriva il debito con gli stessi limiti, e la catena di un batch precedente viene ri-verificata con il piano **corrente**: un `resume` che debba ri-verificare un debito su un criterio `quality` richiede lo stesso `allow_classes`, altrimenti si ferma con `ineligible_class` (fail-closed). Il debito ereditato non viene mai rigiudicato per classe: si controllano solo i criteri che uno stage apre. Il motore non guarda affatto le classi (condona per id), ed è per questo che prompt e digest non cambiano. Perché esiste: nel batch 32 l'ultima milestone era a 81/84 e l'unico criterio nuovo che falliva, AC-6.14, è `quality`; a rifiutare il debito è stata la regola di classe, non il numero di criteri (§2.3). Abilitarla fa finire l'esito `completed_with_debt` (exit 3), mai `completed`, e poiché M6 è l'ultima milestone non c'è uno stage successivo in cui ripagarlo.

Effetti: lo stage diventa `accepted_with_debt` (mai `accepted`); lo stage successivo riceve `progress.debt_ids` (congelato);
il motore accetta un milestone che fallisce solo quegli id **finché risultano falliti al checkpoint** (un debito riparato non può
essere rotto di nuovo) e li mostra come blocco "Technical debt" (id, classe, messaggio; non un'istruzione). Il batch non può mai
finire `completed` con debito aperto: finisce `completed_with_debt` (exit code 3 del worker). Un debito si ripaga semplicemente
passando il test.

### 3.4 Versione 2.15

| Funzione | Chiave | Default |
|---|---|---|
| **Rotazione dei work item**: un tentativo che non migliora il checkpoint conta come stallo del suo work item; il tentativo successivo punta all'item ancora fallente con meno stalli (parità: ordine di definizione). I limiti noop/repeat crescono fino al numero di item ancora fallenti. | `agent.rotate_work_items` | off |
| **Lezioni oneste**: il dream conosce i tool dell'esecutore; senza `Bash` non può consigliare di eseguire/provare nulla né scrivere di turni e budget. | `memory.tool_aware_lessons` | off |
| Failure learning **saltato** se nessun tentativo ha modificato il workspace (`failure_learning = {status: skipped, reason: no_edits_observed}`). | — (con `learn_from_failures`) | — |
| **Workspace embedded** (sperimentale): i file di testo del workspace, numerati come l'output di Read, in ogni prompt. Un file che non entra nel budget è escluso per intero e nominato. | `agent.embed_workspace`, `agent.embed_workspace_max_chars` | off, 70000 |
| `engine_options` del piano accetta anche `rotate_work_items`, `tool_aware_lessons`, `embed_workspace`, `embed_workspace_max_chars`. | | |
| **`CompletedRejection`**: un errore dichiarato da oMLX dopo il keepalive (`invalid_tool_call`, `incomplete_tool_call`) non rende più la sessione "incerta": budget regolato come esito noto, sessione utilizzabile, **una sola** riproposizione della stessa richiesta (evento `completed_rejection_retry`); la seconda di fila è fatale. | automatico | — |

Il tetto di **8 tentativi per milestone** (`ledger.validate_limits`) è un limite di sicurezza e non è stato cambiato: più tentativi
si ottengono con più round (`max_rounds` fino a 5).

---

### 3.5 Versione 2.16 — batch generico

- **Profili del runner** (`plan.profile`): `spark` (invariato: Wordfreq + stage M1–M6, gate visivo) e `project` (nuovo): il progetto dell'utente viene congelato in
  `work/<batch>/source/project`; ogni job copre **tutte** le milestone; nome del job `<batch>-<modello>-project[-rN]`. Etichette di modello libere nel profilo
  `project` (nel profilo `spark` restano `qwen4`/`qwen36`); i controlli di sicurezza (nessuna credenziale inline, contesto e turni condivisi, probe di avvio del worker)
  restano, quelli propri della validazione Spark (64 GiB, Headroom obbligatorio, id di modello fissi) valgono solo per `spark`.
- **Backend di esecuzione** (`plan.execution`): `docker` (default storico: container + relay host + percorsi `/work`,`/fixtures`,`/state`) o `local` (python del venv dalla copia
  congelata del controller, percorsi dell'host, oMLX diretto, nessun relay). L'identità nativa è quella del relay (docker) o del listener diretto (local).
- **Round, checkpoint, riprese e debito nel profilo `project`**: vedi §8.7. Riprese anche da un batch fermato a metà job (`last_stage`).
- **CLI** `llmstack/tools/three_loop_batch.py` (+ `bin/three_loop_batch.bash`): batch file → piano; `doctor` in sola lettura; `discover` per il blocco `model`; `docker` per
  costruire/avviare il container; sostituisce `replay_qwen4_only.py`, `retry_qwen4_m1.sh` e `check_qwen4_settings.sh` (che restano nella cartella dei run solo come storico).
- Chiavi nuove del piano: `profile`, `project.config`, `execution`, `budget`; opzioni del motore esposte in `engine_options`: `workspace_map`, `embed_spec`.

### 3.6 Versione 2.18 — risposte visive malformate (retry opzionali)

Emerso dal vivo in `qwen36-offline-01`: la risposta del revisore visivo per uno screenshot era completa (`finish_reason: stop`) ma non era un verdetto valido, quindi l'intero gate si è fermato
e il batch è finito `blocked` — e la risposta grezza non era stata conservata. La 2.18 cambia due cose.

- **Sempre registrate.** Una risposta che arriva completa ma non rispetta lo schema del verdetto viene salvata nel report dell'immagine sotto `malformed_attempts`: numero del tentativo, errore, `finish_reason`,
  id della richiesta, usage, il testo stesso (primi 4000 caratteri, con la lunghezza, un indicatore di troncamento e lo SHA-256 del testo intero). L'aggregato ora riporta l'errore
  vero ("Visual review failed: Every visual check requires …") invece di un secondario "schema or stage is invalid". Vale anche con i retry spenti.
- **Ritentate solo se richiesto.** Chiave di piano `visual_retries` (0–3, solo profilo `spark`; CLI `--visual-retries N`, file batch `options.visual_retries`; predefinito 0 = come prima).
  Con `N > 0` la **stessa richiesta** viene rimandata fino a `N` volte in più per immagine, **solo** se la risposta era completa e le impostazioni non sono cambiate (il controllo post-volo
  gira dopo ogni tentativo). Nient'altro viene ritentato: un errore di trasporto o un timeout (lo stato nativo è incerto, la revisione si ferma), una risposta incompleta (`length`), tool call o
  ragionamento nella risposta, un modello sbagliato, un usage incoerente, un cambio di impostazioni — e mai un verdetto *valido*, nemmeno negativo o inconcludente (è un giudizio, non una malformazione).
  È un'eccezione voluta e stretta a "nessun replay automatico", scelta dal piano e congelata in esso.
- **Contabilità.** Ogni tentativo conta: `native_post_attempts` = 1 + risposte malformate registrate; l'`usage` dell'aggregato include i tentativi falliti; `max_native_calls` diventa
  `5 × (1 + N)`; l'aggregato registra `malformed_retries_allowed` e `malformed_retries_used`. Il runner ri-deriva tutto all'accettazione dello stage e rifiuta prove che non
  corrispondono al piano (retry registrati in un batch che non li ammetteva, usage sbagliato, record mancante). Con i retry spenti i report mantengono la forma precedente,
  più `malformed_attempts` solo se una risposta malformata è davvero avvenuta.

### 3.7 Versione 2.19 — passo esplorativo sul checkpoint (opzionale)

Emerso in `qwen36-offline-02` (M3): il seed superava AC-3.7 e AC-3.17 solo perché i drone non venivano mai mossi. Ogni correzione vera li faceva muovere, esponeva bug reali, perdeva quei due
passaggi *protetti* e veniva annullata: 16 tentativi di fila scartati (vedi registro prove). La regola del motore — un nuovo fallimento non si può scambiare con un totale maggiore — protegge il
lavoro già fatto, ma blocca anche una milestone il cui checkpoint contiene passaggi vacui.

- **Opzione** `progress.explore_after` (intero ≥ 2, assente = spenta; piano `engine_options.explore_after`, CLI `--explore-after N`). Dopo `N` tentativi di fila senza miglioramento (contando il candidato
  stesso), **un** candidato può diventare la nuova base anche se perde passaggi del checkpoint, purché valga **tutto** questo: l'esecutore è terminato bene; guadagna almeno tanti criteri quanti ne perde
  (il punteggio non scende mai); tutto ciò che perde appartiene alla milestone **corrente** (nulla di una milestone precedente); non è la seconda esplorazione della milestone (al massimo una per job di
  milestone); non supera già tutto (quella è l'accettazione normale).
- **Cosa cambia**: il checkpoint (`best_*`) si sposta sul candidato; i contatori di stallo ripartono; lo step registra `explorations` (`attempt`, `gained`, `lost`, `passed`, `from_passed`), la voce di storia del
  tentativo riceve `explored: true` e il motore emette l'evento `checkpoint_explored`. Il prompt successivo è costruito come sempre dal nuovo checkpoint, quindi i criteri prima nascosti compaiono come
  normali fallimenti con i loro messaggi reali; non viene aggiunto testo.
- **Cosa non cambia**: l'accettazione richiede ancora tutti i test, una milestone precedente non si può mai scambiare, la regola non abbassa mai `best_passed`, e con l'opzione assente non cambia nulla (digest, prompt, stato).
- **Limiti**: toglie una trappola, non rende il modello capace di correggere ciò che poi vede. Al massimo una esplorazione per job di milestone limita anche il rischio di oscillare tra basi diverse.
  Il round 3 registrato di `qwen36-offline-02` sarebbe qualificato al tentativo 2 (guadagna AC-3.12 e AC-3.13, perde AC-3.7 e AC-3.17).

## 4. Test

Esecuzione (usare sempre `python -m pytest`, altrimenti `from tests…` non si risolve):

```bash
cd /Users/enricopapalini/LocalAI/kowalski-unified
env/bin/python -m pytest tests/three_loop -q -p no:cacheprovider     # motore, runner, memoria, CLI batch (≈1300 test, ~35 s)
env/bin/python -m pytest tests -q -p no:cacheprovider                 # tutto (2891 passati, 5 saltati per progetto, ~2,5 min)
```

Stato: **tutti i test passano** (2957, 5 saltati: controlli con subprocess solo-tokenizer/Bonsai e un test del CLI installato che richiede opt-in esplicito). Due test dell'audit (`tests/audit/test_backend_dashboard.py::test_all_native_reasoning_fields_refused_in_non_thinking_mode[reasoning|thinking]`)
fallivano già sul codice di base: aspettavano l'errore "Unexpected reasoning" e ricevevano "Unsupported native reasoning representation". Causa principale:
`protocol.openai_to_anthropic` giudicava la *rappresentazione* (`reasoning`/`thinking` non sono supportati) **prima** di guardare la modalità, quindi in modalità
senza thinking un campo di ragionamento diverso da `reasoning_content` veniva classificato come "rappresentazione non supportata" invece che come ragionamento
inatteso. Ora, senza thinking, qualsiasi campo di ragionamento non vuoto è "Unexpected reasoning in the non-thinking baseline"; con thinking restano valide le regole
precedenti (solo `reasoning_content` è supportato). Test aggiunti in `tests/m4/test_reasoning_history_and_empty_retry.py`.

Metodo seguito:

- **Rosso → verde**: ogni comportamento nuovo ha un test che fallisce sul codice precedente (copiando i test in un albero `git archive HEAD`
  sotto `/tmp/head_tree`) e passa sul nuovo.
- **Golden test** (`test_golden_2_12.py`, `golden_2_12.json`): con ogni opzione spenta prompt e digest congelati restano byte-identici.
- **Mutation testing a mano**: per le parti più delicate (engine/waiver del debito, `accepted()`, rotazione, `CompletedRejection`) si
  sono introdotti difetti mirati e verificato che almeno un test fallisse. Unico superstite: un controllo ridondante per costruzione.
- Verifica read-only sull'archivio reale (es. simulare una ripresa da un batch esistente) prima di ogni rilancio.
- File di test principali: `test_l2_progress`, `test_attempt_digest`, `test_l3_library`, `test_l3_seed`, `test_l3_runner`,
  `test_failure_learning`, `test_round_seed_checkpoint`, `test_budget_knobs`, `test_metrics_summarizer`, `test_chained_resume`,
  `test_debt_engine|policy|prepare|runner`, `test_work_item_rotation`, `tests/m4/test_completed_rejection.py`,
  `tests/audit/test_completed_rejection_engine.py`, `tests/m4/test_reasoning_history_and_empty_retry.py`.

---

## 5. Errori incontrati e fix

| # | Sintomo | Causa | Fix |
|---|---|---|---|
| 1 | M1 si fermava dopo 5 tentativi | Nessun recupero tra round | Round di recupero (`max_rounds`), seed dal miglior prodotto. |
| 2 | Gate visivo rifiutava pagine che passavano tutti i test | Renderer definito ma mai chiamato | Suggerimenti di round generici (poi resi meno invasivi) e rifiuto visivo mai riseminato. |
| 3 | `check_spark_visual` rifiutava `"True"`, `yes`, `1` | Parsing booleano troppo rigido | Accettati `true/yes/1` e `false/no/0/null`. |
| 4 | Contesto saturo da vecchio ragionamento | Tutti i `reasoning_content` reinviati | `reasoning_history = latest`. |
| 5 | Risposta vuota (solo ragionamento) fatale | Sessione avvelenata al primo vuoto | `EmptyCompletionError` con un solo retry. |
| 6 | Batch 18–20 non partivano | Docker giù, relay orfano sulla porta 8766 | `check_container()`, pulizia relay solo per fallimenti pre-loop. |
| 7 | `repeat_limit=3` non aveva effetto | Il motore usava 2 fisso | C5 (dichiarato come cambio di comportamento per Spark). |
| 8 | `preparation.json` con `seed_sha256` stantio | Seed sostituito dopo la preparazione | Aggiornato quando il seed è un checkpoint. |
| 9 | Batch 24/25: "Acceptance inputs do not match the frozen job" | Ripresa di una ripresa: gli stage riusati andavano verificati dal batch che li aveva prodotti | `lineage_worker()`: ogni stage riusato è ricontrollato contro le prove del suo batch d'origine. |
| 10 | M4 fermo a 51/52 per 40+ turni senza edit | AC-4.7: uno "snap" del drone a (13,10) sposta 0.63 tile in un tick (>14/60+0.1); il modello non vedeva il numero | Diagnosi (`/tmp`), poi *technical debt* per proseguire; nessun suggerimento al modello. |
| 11 | Batch 27/28: `verify_previous() takes 2 positional arguments but 3 were given` | L'helper `prepare_stage.py` congelato nei batch vecchi non conosce il debito | L'argomento extra si passa solo quando c'è debito. |
| 12 | Resume perdeva il checkpoint 51/52 | Round "senza progresso" rifiutati; il batch bloccato non registrava la riga dello stage | `require_progress=False` in ripresa; uso di `recovery` e di `last_stage` (round interrotto), con controllo hash. |
| 13 | Checkpoint M5 rifiutato come "earlier milestone failure" | AC-4.7 (M4) è debito ereditato | Gli id ereditati (`frozen-inputs.debt_inherited`) non contano come regressione. |
| 14 | Batch 29 round 3 bloccato | Probe del tool-gate → risposta vuota → Headroom 422 → il runner riconosce una "readiness rejection" solo per Wordfreq | **Aperto**: rilanciare; opzione di estendere la regola agli stage Spark (non fatto). |
| 15 | Batch 30: 8 tentativi/3 round sullo stesso criterio | Il prompt è sempre scoped sul *primo* work item con un fallimento; AC-5.10 ha il messaggio più opaco; AC-5.8/5.11/5.12 mai tentati | Rotazione dei work item (2.15); in batch 31 AC-5.12 risolto. |
| 16 | Lezioni di memoria che dicono "esegui una probe scriptata" | L'esecutore non ha Bash; i dream di round falliti descrivevano il processo, non il codice | `tool_aware_lessons`; failure learning saltato senza edit. |
| 17 | Batch 31 bloccato al tentativo 8 ("Managed session is unowned, busy, or uncertain") | **Non è memoria/OOM**: oMLX ha completato la generazione, ha rifiutato una chiamata di tool malformata (`invalid_tool_call`) e, a keepalive già inviato (HTTP 200), l'ha messa nel corpo; l'adapter la leggeva come "model mismatch" (502) → gateway: stato incerto, budget pendente | `CompletedRejection` (§3.4): classificazione corretta, budget regolato, un retry. |
| 18 | Due test dell'audit falliti fin dal codice di base (`...refused_in_non_thinking_mode[reasoning\|thinking]`) | La rappresentazione del ragionamento era giudicata prima della modalità | `protocol.openai_to_anthropic`: senza thinking ogni campo di ragionamento è "Unexpected reasoning" (§4). |
| 19 | `micro-01`: batch bloccato subito con "Managed session is unowned, busy, or uncertain"; `loop-console.json`: "Set workflow.workspace_approved only after reviewing dev_root" | La config generata da `three_loop_batch` non aveva `workspace_approved` / `allow_verification_code` / `allow_agent_edits` (il profilo Spark le aveva nel profilo salvato) | `build_plan` le imposta; test `test_the_generated_config_carries_the_approvals_that_three_loop_run_requires`. |
| 20 | `micro-02`: ogni tentativo `request_rejected` con 0 chiamate native ("Configured Read limits require Claude Code >=2.1.332") | `claude` dell'host 2.1.293; il controllo avviene a ogni tentativo, quindi un intero batch di round andava sprecato | `doctor` controlla la versione del client sul `PATH` dei job; installazione privata di 2.1.332 (§8.3). |
| 21 | `failure_classes` tutte `regression` nel batch 32 (M5, M6) | La metrica contava un criterio fallito di una milestone precedente (debito ereditato e ammesso) come regressione | `failure_class(rows, stage, waived)` ignora gli id ammessi. Inoltre un job `project` **completato** aveva metriche vuote (nessuna milestone ferma): ora è misurato per milestone con tentativi (`<job>:<M>`). |

Come si distingue un problema di memoria da uno di protocollo: `ps -p <pid oMLX>` (vivo? RSS), `vm_stat`/`memory_pressure`,
`~/.omlx/logs/server.log` (cercare `Tool call generation failed`, `JSON keepalive request failed`, `memory`), `~/.omlx/logs/crash.log`,
`<job>/relay-audit.jsonl` (`http.end` con `http_status`).

---

## 6. Stato attuale e limiti noti

- **Spark Run 2D**: dopo il batch 32 M1–M3 sono accettati, M4 e M5 sono `accepted_with_debt` (AC-4.7, AC-5.10) e **M6 è a 81/84** con AC-6.14 (`quality`, non ammesso come debito) unico criterio nuovo
  che fallisce. Per chiuderlo serve una correzione del modello (due round senza modifiche suggeriscono che non la formulerà), un cambio nel design di SPEC/test, o una decisione esplicita dell'operatore: dalla 2.17 questa decisione è l'opzione di piano `debt.allow_classes: ["quality"]` (§3.3, comandi in §8.11); il controller non la prende mai da solo.
- (storico, prima del batch 32) stima: M5 può chiudere, forse con AC-5.10 come debito;
  M6 (UI, audio, persistenza, 20 criteri) è l'incognita e probabilmente porterà altro debito.
- La rotazione e le altre opzioni 2.15 sono verificate da test e dal batch 31 (la rotazione ha funzionato), ma `embed_workspace` **non è stato
  provato dal vivo**: su M5 `sim.js` da solo vale ~52k caratteri numerati; servono `EMBED_CHARS≥100000` (≈31k token su 57k di finestra) e
  il rischio è lo sforamento del contesto. Possibile problema non verificato: l'`Edit` di Claude Code può richiedere un `Read` precedente.
- `CompletedRejection` è provato da test e dal sorgente di oMLX (`server.py`, `_ToolCallGenerationError`), non da una registrazione reale del corpo.
- Le "readiness rejection" pre-engine sono riconosciute solo per Wordfreq: un probe del tool-gate fallito all'avvio di uno stage Spark blocca il batch.
- I round "costanti" richiesti dal debito devono essere dentro lo stesso batch (i round dei batch precedenti non contano).
- Il **profilo `project`**, il **backend `local`** e la **CLI generica** sono coperti da test offline (≈1300 test nel pacchetto `three_loop`) e, dal vivo, da una sola esecuzione **a percorso felice** sul micro
  progetto (§8.10: tre milestone, un tentativo ciascuna). Non ancora visti dal vivo: round di recupero, debito tecnico e `resume` nel profilo `project`, il backend `docker` per job `project`, un progetto con interfaccia grafica.
- `summarize_three_loop_runs` capisce solo i nomi dei job Spark (`…-qwen4-m1…m6`); per il profilo `project` leggi `result.json` (`project_jobs`, `metrics`) o usa `three_loop_batch.bash status`.
- Il Dockerfile (`docker/three-loop/Dockerfile`) è un template ricostruito dall'immagine usata, **non ricostruito** né provato in questa sessione.
- Nel backend `local` manca il registro del relay (`relay-state.json`); l'incertezza nativa è tracciata solo da gateway e budget nativo.
- Il profilo `project` non ha un gate visivo: per progetti con interfaccia serve un verificatore che controlli anche l'aspetto.

---

## 7. Guida 1 — Scrivere le specifiche per un progetto da zero

Un progetto three-loop è una cartella **congelata** (l'agente non la vede e non può modificarla):

```
mio-progetto/
├── threeloop.json        # configurazione (vedi sotto)
├── SPEC.md               # specifica: milestone e criteri (l'unica fonte di verità per il modello)
├── seed/                 # punto di partenza del workspace (di solito solo un README)
└── hidden_tests/         # verificatore indipendente (il modello non lo vede mai)
```

La cartella del run (`run_dir`) deve stare **fuori** dal checkout di Kowalski, da `~` e dalla cartella del progetto; il candidato è sempre `run_dir/workspace`.

### 7.1 SPEC.md

Regole del parser (`reference/spec.py`, configurabili in `threeloop.json → milestones`):

- Una milestone è un'intestazione `## M1 — Titolo` (livello 2–4; separatore `—`, `–`, `-` o `:`). Il corpo arriva alla prossima intestazione dello stesso livello o superiore. Un id duplicato è un errore.
- Un **criterio** è una riga che inizia con `- **AC-<m>.<n>** testo` (regex `^\s*[-*]\s+\*\*(AC-[\w.]+)\*\*`). Gli id devono essere unici.
- Le milestone sono **cumulative**: il verificatore dell'N-esima esegue anche i test delle precedenti (così le regressioni si vedono).

Scheletro:

```markdown
# nome-progetto — specifica

Vincoli validi per ogni milestone (linguaggio, nessuna dipendenza esterna, struttura delle cartelle, interfaccia pubblica…).

## M1 — Fondamenta
Breve descrizione.

- **AC-1.1** `parse("a,b")` restituisce `["a", "b"]`.
- **AC-1.2** `parse("")` restituisce `[]` e non solleva mai eccezioni.

## M2 — Funzione successiva
- **AC-2.1** …
```

Lezioni emerse dagli esperimenti (da applicare *alla progettazione della specifica e dei test*, non come suggerimenti al modello in corsa):

1. **Ogni criterio deve essere verificabile da un test in modo meccanico**, con valori numerici e tolleranze esplicite
   (`±1 tick`, `1e-6`), non aggettivi ("fluido", "corretto").
2. **Dichiara prima l'interfaccia osservabile** (per un gioco: un hook `window.SparkRun` con `getState()`, `step(n)`, `reset()`, `input()`,
   `debug.*`; tempo a tick fissi; RNG con seed). I test pilotano l'hook, non il DOM: sono deterministici e indipendenti dai nomi interni.
3. **Una milestone = 10–20 criteri**, raggruppati in sottosistemi coerenti (vedi *work items*). Troppi criteri per milestone
   o criteri accoppiati a stati molto diversi fanno stallare il modello.
4. **Tieni la SPEC cumulativa sotto ~40 KB** (il preparatore di Spark la incorpora nel prompt solo se ≤ 40.000 byte): il modello locale ha 65k token di finestra.
5. **I messaggi di fallimento dei test sono il solo segnale che il modello riceve.** Un messaggio opaco
   (`bitsRemaining: expected 20, got 19`) ha bloccato 11 tentativi e 3 round; uno che dice *cosa è stato fatto nel test* e *cosa si è osservato*
   in termini di dominio (`dopo aver mangiato 1 bit con 21 rimasti: attesi 20 rimasti, trovati 19`) è molto più utile. Scrivi messaggi `atteso/trovato` brevi (≤ 600 caratteri, i percorsi dei test e del workspace vengono oscurati dal controller).
6. **Un test per criterio, con id = id del criterio** (così fallimenti e regressioni sono mappati 1:1) e un campo `cls` (classe) per ogni test:
   `rules`, `scoring`, `movement`, `timing`, `geometry`, `ai`, `input`, `audio`, `persistence` possono diventare debito tecnico;
   `visual`, `hook-contract`, `dom`, `quality`, `real-play` no (vedi §3.3).
7. **Il baseline deve fallire**: sul seed i test devono fallire tutti (il controller registra la matrice id→milestone e rifiuta cambi di identità).
8. **Autotest e controlli negativi** per il verificatore stesso (nelle fixture Spark: `selftest.mjs`, `negative-controls.mjs`): un test che passa sempre è peggio di nessun test.
9. **Evita di dipendere da nomi di funzione o file interni**: "Do not assume internal filenames" è nelle regole dell'agente.
10. **Raggruppa i criteri in work item** (3–6 per milestone, ordine di dipendenza): ogni item è un incarico piccolo con istruzioni mirate; con
    `agent.rotate_work_items` l'item bloccato viene messo da parte. Ogni item: `id`, `title`, `milestone`, `criteria` (id esistenti), `instructions`.
11. **Il seed della M1 è solo documentazione** (README); le milestone successive partono dal prodotto accettato della precedente.
12. Se il progetto ha una parte visiva, prevedi un **controllo visivo separato** (nel runner Spark: 5 revisioni di immagini, una di controllo negativo).

### 7.2 hidden_tests e verificatore

Qualsiasi runner va bene se scrive **JUnit XML** (pytest `--junitxml`, Jest, Vitest, go-junit-report, Surefire, Gradle) oppure il piccolo
**JSON**:

```json
{"results": [{"id": "AC-1.1", "milestone": "M1", "pass": false, "message": "atteso …, trovato …", "details": "…", "cls": "rules"}]}
```

La mappa test→milestone usa una regex su file/classe/nome (`verify.milestone_from`; es. `(?i)test_(m\d+)_` per file `test_m1_*.py`).
Segnaposto nel comando (`verify.command`): `{python}`, `{unittest_runner}` (runner unittest→JUnit incluso), `{tests}`, `{report}`,
`{workspace}`, `{milestones}`, `{artifacts}` (cartella persistente fuori dalla copia usa-e-getta). Il verificatore gira su una **copia** del workspace.

Esempio minimo (stile Wordfreq, Python `unittest`; i veri file sono in `examples/three-loop/wordfreq/hidden_tests/`): `_support.py`
fornisce `api(nome)` (importa il pacchetto dal workspace e produce un messaggio chiaro se manca) e `Case` (messaggi `atteso/trovato`
al posto del generico `x != y`); `test_m1_tokenize.py`:

```python
"""M1 — Tokenizer."""
from _support import Case, api

class TestTokenize(Case):
    def check(self, text, expected, ac):
        got = api("tokenize")(text)
        self.assertEqual(got, expected, f"tokenize({text!r}) returned {got!r}, expected {expected!r} ({ac})")

    def test_ac_1_1_lowercase(self):          # il file test_m1_*.py lo mappa alla milestone M1 (verify.milestone_from)
        self.check("Hello World", ["hello", "world"], "AC-1.1: words are lower-cased")
```

Il messaggio dice *quale funzione*, *con quale input*, *cosa è tornato*, *cosa ci si aspettava* e *quale criterio*: nel loop è l'unica
vista del modello sul test. L'id del test diventa `test_m1_tokenize.TestTokenize.test_ac_1_1_lowercase`.

Per progetti web/browser vedi la fixture Spark (`examples/three-loop/spark-run-2d/acceptance/run.mjs`: Node + Playwright, report JSON,
`--milestones M1,…,Mk`, screenshot di evidenza).

### 7.3 threeloop.json

Le chiavi sconosciute sono **rifiutate** (un refuso non deve disattivare una salvaguardia). Percorsi relativi alla cartella del file.
Scheletro commentato (parti dall'esempio `examples/three-loop/wordfreq/threeloop.json`):

```json
{
  "project": "mio-progetto",
  "context": "una frase che descrive il progetto per il modello",
  "spec": "SPEC.md",
  "seed": "seed",
  "milestones": {
    "heading": "^(#{2,4})\\s+(M\\d+)\\s*(?:—|–|-|:)\\s*(.+?)\\s*$",
    "criterion": "^\\s*[-*]\\s+\\*\\*(AC-[\\w.]+)\\*\\*"
  },
  "verify": {
    "tests": "hidden_tests",
    "command": ["{python}", "{unittest_runner}", "--tests", "{tests}", "--out", "{report}"],
    "report": "junit",
    "milestone_from": "(?i)test_(m\\d+)_",
    "timeout_s": 120
  },
  "agent": {
    "tools": "Read,Write,Edit,Glob,Grep",
    "per_call_timeout_s": 1800,
    "rules": ["Regole di progetto brevi e concrete (cosa è il deliverable, cosa non fare)."],
    "work_items": [],
    "attempt_digest": true,
    "symbol_index": true,
    "rotate_work_items": true
  },
  "budget": { "max_attempts_per_milestone": 8 },
  "progress": { "plateau_limit": 8, "repeat_limit": 3, "strategy_switches": 1, "noop_limit": 3 },
  "memory": {
    "enabled": true,
    "spec_check": true,
    "learn_from_failures": true,
    "tool_aware_lessons": true
  }
}
```

Note: `agent.symbol_index` ha effetto con `agent.workspace_map: true`; `workspace_map` ed `embed_spec` compaiono nel preparatore Spark
(`prepare_stage.py`, opzione `prompt_aids`). I campi USD (`total_usd`, `per_call_budget_usd`…) ereditati dal riferimento **non** controllano nulla.
`max_attempts_per_milestone` ≤ 8.

### 7.4 Checklist prima del primo lancio

- [ ] La SPEC ha almeno una milestone, id unici, criteri con tolleranze numeriche, interfaccia pubblica dichiarata.
- [ ] `three-loop check` (§8) mostra i milestone attesi e un baseline **tutto fallito**, con `unmapped: 0`.
- [ ] Ogni test ha un messaggio `atteso/trovato` comprensibile; classi assegnate.
- [ ] I test sono deterministici (seed, tempo a tick, niente rete/orologio) e stabili su 3 esecuzioni.
- [ ] Una *implementazione di riferimento* scritta a mano li passa tutti (altrimenti stai chiedendo l'impossibile al modello).
- [ ] I work item coprono tutti i criteri di ogni milestone.

---

## 8. Guida 2 — Lanciare three-loop in locale su un progetto nuovo

### 8.1 Quale modo usare

| Modo | Comando | Quando |
|---|---|---|
| **B. Batch generico** (consigliato) | `bin/three_loop_batch.bash init/start/resume/status/doctor/discover/docker` | Qualsiasi progetto con un `threeloop.json`. Round di recupero, ripartenza dal miglior checkpoint, riprese tra batch, libreria L3, debito tecnico, metriche. Backend **`local`** (venv, senza Docker) o **`docker`**. Profilo `project` (qualsiasi progetto) o `spark` (la validazione Wordfreq + Spark Run 2D). |
| **A. Nativo** | `bin/kowalski.bash three-loop check/run/status/resume` | Una sessione gestita Kowalski, un solo run, controllo manuale (vedi §8.9). Niente round di recupero né debito. |

In sintesi: **per un progetto nuovo usa il modo B con `profile: project` e `execution.backend: local`**, a meno che non ti serva l'isolamento di un container.

### 8.2 Prerequisiti comuni

- macOS con **oMLX in esecuzione** e il modello caricato (nel nostro caso `mlx-community--Qwen4-35B-A3B-4bit`).
- **Claude Code CLI ≥ 2.1.332** (il client verificato; Node ≥ 22 per il pacchetto npm) per il coding L1. Un client più vecchio (es. 2.1.293) fa partire la sessione ma **ogni tentativo
  fallisce subito** con "Configured Read limits require Claude Code >=2.1.332": `doctor` ora controlla la versione. Se il `claude` globale è più vecchio, installa la versione verificata in una cartella privata
  e mettila per prima nel `PATH` dei job (vedi §8.3).
- Il **venv del repository** (`env/`) con le dipendenze di `llmstack` (`rich`, `psutil`).
- Opzionali: **Headroom** (compressione delle richieste, in un venv separato) e, solo per verificatori browser, Node + Playwright + Chromium.

### 8.3 Configurare l'ambiente locale (backend `local`, senza Docker)

```bash
cd /Users/enricopapalini/LocalAI/kowalski-unified
bash bin/install_kowalski.bash                          # crea env/ (vedi INSTALL.md)
env/bin/python -c "import llmstack, psutil, rich; print('ok')"
brew install node@22 && npm install -g @anthropic-ai/claude-code    # se manca; poi: which claude
# opzionale, Headroom in un venv isolato (INSTALL.md): ~/headroom-env/bin/headroom
# opzionale, verificatori browser: npm install playwright  e un Chromium (variabile PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH
# da passare con "execution": {"backend": "local", "env": {...}} nel batch file)
bin/three_loop_batch.bash doctor mio-batch.json         # controlla tutto, in sola lettura (vedi §8.6)
```

Come funziona: il job lancia `llmstack serve/status/loop/stop` con il **python del venv** dalla copia congelata del controller
(`work/controller-<job>`), con percorsi dell'host, e il gateway parla **direttamente** con oMLX (trasporto `local`,
`http://127.0.0.1:8000/v1`). Non servono né il container né il relay host.

Cosa cambia rispetto a Docker (da conoscere):

- **Isolamento più debole**: niente rete a ponte, utente non-root, `--cap-drop ALL`, limite di RAM. Claude CLI gira con i tuoi permessi
  (resta limitato dal launcher `--safe-mode --restricted` e dai soli tool `Read/Write/Edit/Glob/Grep`, ma senza sandbox del sistema
  operativo). Se il progetto o il suo verificatore non sono di fiducia, usa Docker.
- **Niente relay**: manca `host-state-<job>/relay-state.json`, cioè il registro del relay che segna come "incerta" un'operazione nativa
  non conclusa. L'incertezza resta tracciata dal gateway (sessione "avvelenata") e dal budget nativo, e il runner la fa valere
  allo stesso modo (stato `blocked`, nessun replay).
- **Porte usate sull'host**: gateway 8790, inferenza 8787 e, con Headroom, 8789/8788. Se un'altra sessione Kowalski le occupa, `doctor` lo segnala.
- L'identità nativa di oMLX (pid + create_time del listener su 8000) è registrata e ricontrollata come nel modo Docker.

**Un client Claude Code privato (se quello globale è più vecchio di 2.1.332).** Non si tocca nulla di globale:

```bash
cd <root>                                              # la cartella root del batch
npm install --prefix tools @anthropic-ai/claude-code@2.1.332    # npm avvisa per Node < 22; il pacchetto include un binario nativo e funziona
tools/node_modules/.bin/claude --version               # 2.1.332 (Claude Code)
```

poi nel file batch (i job e `doctor` cercano `claude` su questo `PATH`):

```json
"execution": {"backend": "local", "env": {"PATH": "<root>/tools/node_modules/.bin:/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin"}}
```

Se Headroom ha bisogno di una cache del tokenizer (uso offline), aggiungi `"TIKTOKEN_CACHE_DIR": "<cartella che contiene già i file tiktoken>"` allo stesso `env`.

### 8.4 Configurare Docker (backend `docker`)

Quando usarlo: isolamento del coding e del verificatore (rete a ponte, `--cap-drop ALL`, 4 GiB di RAM, utente non-root, solo `/work`,
`/fixtures`, `/state` montati), oppure verificatori con dipendenze che non vuoi sull'host. È il backend del profilo `spark`.

Cosa contiene il container (verificato sul container dell'esperimento): Python 3.12 con `rich`, `psutil`, `pytest`, `playwright`; Node 22;
Chromium; Claude Code CLI (2.1.332); utente non-root con `HOME=/work/home`. oMLX resta sull'host: il container lo raggiunge tramite un
**relay host** (`llmstack.omlx_host`, porta 8766, avviato dal runner per ogni job) a `host.docker.internal`.

```bash
# 1. batch file con execution: {"backend": "docker", "container": "three-loop"}  (vedi §8.5)
# 2. stampa i comandi (non esegue nulla)
bin/three_loop_batch.bash docker mio-batch.json --image three-loop:local
# 3. costruisci l'immagine dal template e avvia il container (solo con --apply)
bin/three_loop_batch.bash docker mio-batch.json --apply build
bin/three_loop_batch.bash docker mio-batch.json --apply run
bin/three_loop_batch.bash doctor mio-batch.json         # verifica container, python/claude dentro, porta 8766
```

- Il **Dockerfile** è `docker/three-loop/Dockerfile`: un *template ricostruito* dall'immagine usata (non ricostruita da questo file: confrontalo
  con la tua macchina; per progetti senza browser puoi togliere Chromium/Playwright).
- `docker run` usa: `--user <uid>:<gid>`, `--cap-drop ALL`, `--memory 4g`, `--add-host host.docker.internal:host-gateway`, i mount
  `<root>/work:/work`, `<root>/fixtures:/fixtures`, `<root>/state:/state`, `<root>/client-secret:/run/secrets:ro` e `HOME=/work/home`.
  `init`/`start` creano le cartelle, `work/home` e la chiave del relay `<root>/client-secret/relay.key` (modo 600, una volta sola).
- **Headroom nel container** (facoltativo): un venv in `<root>/work/headroom-runtime` (`docker exec <container> python -m venv /work/headroom-runtime`
  e `/work/headroom-runtime/bin/pip install 'headroom-ai[proxy,code]==0.27.0'`, con la cache dei tokenizer come nel README principale);
  nel batch file `"headroom": {"executable": "/work/headroom-runtime/bin/headroom"}` (percorso **dentro** il container). Senza `headroom` non viene usato.
- **Verificatori browser**: `NODE_PATH=/work/tools/node_modules` e `PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH=/usr/bin/chromium` sono già passati ai comandi;
  installa Playwright in `<root>/work/tools` (`docker exec -w /work/tools <container> npm install playwright`).
- Dopo un riavvio del Mac: Docker Desktop, poi `docker start <container>` (il runner fallisce subito e chiaramente se non gira).

### 8.5 Descrivere il batch: il batch file

Un solo file JSON (le chiavi che iniziano con `_` sono commenti). Esempio completo: `examples/three-loop/micro-textkit/batch.example.json`;
per Spark: `examples/three-loop/spark-run-2d/batch.example.json`. Percorsi relativi = relativi al batch file.

| Chiave | Significato |
|---|---|
| `root` | Cartella dei run (creata se manca): `work/`, `fixtures/`, `state/`, `plans/`, `record-command.sh` (giornale dei comandi). Fuori dal checkout. |
| `profile` | `project` (default: qualsiasi progetto) oppure `spark`. |
| `project` | Solo `project`: il `threeloop.json` (o la sua cartella). Viene **congelato** con il controller. |
| `execution` | `{"backend": "local"}` (default) oppure `{"backend": "docker", "container": "nome"}`; opzionali `container_python`, `env` (variabili extra per i comandi). |
| `python` | Python che esegue il worker (default: `env/bin/python` del repo). |
| `name_prefix` | Prefisso dei nomi batch (`<prefix>-NN`); default: nome della cartella del progetto. |
| `model` | `api_model`, `target` (snapshot dei pesi), `api_key_file` (file della chiave oMLX), opzionali `label`, `base_url`, `tokenizer_path`, `text_only`, `sampling`, `thinking` (on/off), `thinking_budget_tokens`, `context_tokens` (65536), `output_tokens` (8192), `max_turns` (20), `source`, `description`. |
| `headroom` | `{"executable": "...", "port", "guard_port", "code_aware"}`; assente = nessun Headroom. |
| `resources` | Sovrascrive il profilo di risorse (default: 64 GiB, riserva OS 8, limite nativo 50). Per 16 GiB di RAM imposta `target_ram_gib` e valori coerenti (contesti ammessi 4096/8192). |
| `options` | Opzioni del batch (§8.6); i flag della riga di comando le sovrascrivono. |

Per ottenere un blocco `model` pronto da oMLX (legge `~/.omlx/settings.json`; scrive il file della chiave solo con `--write-key`, modo 600):

```bash
bin/three_loop_batch.bash discover                                   # elenca i modelli
bin/three_loop_batch.bash discover --model mlx-community--Qwen4-35B-A3B-4bit --write-key --key-file ~/.config/three-loop/omlx.key
```

### 8.6 I comandi e le opzioni

```bash
bin/three_loop_batch.bash doctor  BATCH.json          # sola lettura: venv, claude, oMLX, modello, porte, progetto/SPEC, orfani
bin/three_loop_batch.bash init    BATCH.json          # scrive solo il piano  <root>/plans/<nome>.json
bin/three_loop_batch.bash start   BATCH.json          # piano + congela + lancia il worker e ATTENDE
bin/three_loop_batch.bash resume  BATCH.json --from <batch>      # nuovo batch che continua uno precedente
bin/three_loop_batch.bash status  BATCH.json [--name <batch>]    # riassunto + prossimo passo suggerito
```

Opzioni (default raccomandati; ordine di precedenza: default < `options` del batch file < flag). I nomi dei flag sostituiscono le variabili dei vecchi
wrapper `retry_qwen4_m1.sh` / `replay_qwen4_only.py`:

| Flag (`options`) | Default | Vecchia variabile | Significato |
|---|---|---|---|
| `--max-rounds` (`max_rounds`) | 3 | `MAX_ROUNDS` | Round per milestone in stallo (1–5). |
| `--round-seed` | `best_checkpoint` | `ROUND_SEED` | Il round di retry riparte dal miglior checkpoint (alias `best`); `predecessor`/`fresh` dal seed di partenza. |
| `--l3-carry on/off`, `--l3-library` | on | `L3_CARRY`, `L3_LIBRARY` | Libreria L3 cross-run. |
| `--read-lines` | 40 | `READ_LINES` | Limite di righe per Read dichiarato nelle regole. |
| `--max-turns` | 20 | `MAX_TURNS` | Turni per conversazione (1–60). |
| `--explore-after N` | spento | `plan.engine_options.explore_after` | Dopo N tentativi in stallo, un candidato che guadagna almeno quanto perde (solo milestone corrente) diventa la nuova base (§3.7). |
| `--visual-retries N` | 0 | `plan.visual_retries` | Solo Spark: tentativi extra quando la risposta completa del revisore visivo non è un verdetto valido (§3.6). |
| `--debt on/off`, `--debt-max-per-stage`, `--debt-max-total`, `--debt-min-stage`, `--debt-allow-class` | on, 2, 3, terza milestone, nessuna | `DEBT*` | Debito tecnico (§3.3). `--debt-allow-class quality` (o `real-play`; ripetibile, oppure `options.debt.allow_classes` nel file batch) è l'abilitazione della 2.17. |
| `--attempt-digest`, `--symbol-index`, `--learn-from-failures`, `--rotate-work-items`, `--tool-aware-lessons` | on | omonime | Opzioni del motore 2.13–2.15 (`--embed-workspace` off). |
| `--workspace-map`, `--embed-spec` | on / on se la SPEC ≤ 40 kB | `PROMPT_AIDS` | Mappa del workspace e SPEC nel prompt (profilo `project`). |
| `--noop-limit` | 3 | `NOOP_LIMIT` | Tentativi senza edit consecutivi prima dell'escalation. |
| `--reuse-wordfreq`, `--prompt-aids` | — | `reuse-wordfreq` | Solo profilo `spark`. |
| `--name`, `--resume-from` | auto `<prefix>-NN` | `RESUME_FROM` | Nome del batch / batch da continuare. |

Nel batch file puoi anche mettere `options.budget` = `{"max_native_calls", "max_total_tokens", "max_run_seconds"}` per job (default 400 / 12.000.000 / 14.400 s;
massimi 10.000 / 100.000.000 / 86.400).

### 8.7 Il profilo `project`: come si comporta

- **Un job per round, tutte le milestone insieme.** Il motore percorre M1…Mn; i test cumulativi proteggono le milestone già passate. Il job termina
  `completed` (tutto accettato) oppure `escalated` alla prima milestone in stallo.
- **Round di recupero**: un job escalato apre un nuovo round, seminato con il **miglior checkpoint** di quella milestone (con tutti i controlli di hash
  e senza regressioni sulle milestone precedenti). `max_rounds` conta i job in stallo sulla **stessa milestone**; un'escalation su una milestone più
  avanzata azzera il conteggio.
- **Debito tecnico** (se acceso): due round consecutivi con lo stesso insieme di test falliti a una milestone ammissibile → i criteri diventano
  `progress.debt_ids` del job successivo (congelati nella fixture, con il *link* che li giustifica nei `frozen-inputs`), che accetta la milestone
  con quei criteri ancora falliti e prosegue. Il job completato viene verificato dal runner (`accepted()`), che **ricostruisce l'intera catena** del debito
  dalle prove dei round precedenti. Esito: `accepted_with_debt` → batch `completed_with_debt` (exit 3); `completed` solo con debito zero.
- **Nessun gate visivo** (è del profilo `spark`); il verificatore del progetto è la sola autorità.
- `result.json`: `project` (esito per modello), `project_jobs` (un record per job: stato, milestone, criteri falliti, hash del summary, eventuale debito aperto),
  `recovery`, `metrics`, `l3`, `controller_revision`, `settings`.
- Le riprese (`resume`) funzionano anche se il batch si è fermato in mezzo a un job: si usa il checkpoint del job interrotto, ricontrollato con gli hash.

### 8.8 Esempio guidato: il micro progetto `textkit`

`examples/three-loop/micro-textkit/`: un pacchetto Python da 3 milestone (slug, word-wrap, CLI), 11 criteri, 12 test nascosti, con work item;
una soluzione di riferimento nei test del repository dimostra che i test sono soddisfacibili e che il seed li fallisce tutti.

```bash
cd /Users/enricopapalini/LocalAI/kowalski-unified
cp examples/three-loop/micro-textkit/batch.example.json ~/micro.batch.json      # poi modifica root, model.target, api_key_file
bin/three_loop_batch.bash discover --model mlx-community--Qwen4-35B-A3B-4bit --write-key --key-file ~/.config/three-loop/omlx.key
bin/three_loop_batch.bash doctor ~/micro.batch.json
bin/three_loop_batch.bash start  ~/micro.batch.json         # attende; in un altro terminale:  ... status ~/micro.batch.json
```

I risultati della prova dal vivo (sezione 8.10) sono riportati di seguito.

### 8.9 Modo A — comandi nativi (una sessione, un run)

1. **Salva il profilo corrente** e preparane uno dedicato (vedi README principale, sezione three-loop). Nel file comune:

```json
{
  "dev_root": "../runs/mio-progetto/workspace",
  "loop_mode": "plan",
  "workflow": {
    "engine": "three_loop",
    "startup": "serve",
    "workspace_approved": true,
    "allow_agent_edits": true,
    "allow_verification_code": true,
    "stop_server_on_complete": false,
    "three_loop": {
      "project_config": "../progetti/mio-progetto/threeloop.json",
      "run_dir": "../runs/mio-progetto",
      "max_run_seconds": 14400,
      "max_native_calls": 400,
      "max_total_tokens": 12000000,
      "max_attempts": 8
    }
  },
  "claude": { "max_turns": 20, "tools": ["Read", "Edit", "Write", "Glob", "Grep"] }
}
```

   - `dev_root` **deve** essere `run_dir/workspace`; `run_dir` nuovo, fuori dal checkout, disgiunto da progetto/test/spec.
   - Tutti e sei i campi di `three_loop` sono obbligatori; limiti: ≤ 86.400 s, ≤ 10.000 chiamate native, ≤ 100.000.000 token, ≤ 8 tentativi per milestone.
   - Imposta i flag di approvazione **solo dopo** aver rivisto workspace e verificatore.
2. **Ispeziona senza modello** (0 chiamate): `bash bin/kowalski.bash three-loop check` esegue il verificatore sul seed.
3. **Avvia la sessione** (Terminale A: `bash bin/launch_kowalski.bash`) e il run (Terminale B: `bash bin/kowalski.bash three-loop run`; `status`; `resume`).
4. **Monitoraggio**: dashboard, `run_dir/state.json`, `run_dir/episodes/<Mx>/attempt_NN/`, `governance.jsonl`, `native-budget.json`.
5. **Esito**: `completed` → prodotto verificato in `run_dir/product`.

Nel modo A le opzioni 2.13–2.15 sono chiavi di `threeloop.json` (`agent.attempt_digest`, `agent.symbol_index`, `agent.rotate_work_items`, `memory.learn_from_failures`,
`memory.tool_aware_lessons`, `progress.noop_limit`, …); `max_rounds`, `round_seed`, libreria L3, `resume_from` e `debt` sono **solo** del modo B.

### 8.10 Prova dal vivo del modo B sul micro progetto

Prima esecuzione dal vivo del batch generico (2026-12-14): micro progetto `textkit`, `profile: project`, `execution.backend: local`, Qwen4 su oMLX, Headroom 0.26 sull'host, thinking acceso (4096), profilo 64 GiB.

| Batch | Esito | Causa / correzione |
|---|---|---|
| `micro-01` | `blocked` prima di qualsiasi chiamata al modello (0 chiamate native) | La config generata non aveva le tre approvazioni richieste da `three-loop run` (`workspace_approved`, `allow_verification_code`, `allow_agent_edits`): il loop si fermava con "Set workflow.workspace_approved only after reviewing dev_root". Il flusso Spark le aveva nel profilo salvato; la config generata dalla CLI no. **Corretto** in `three_loop_batch.build_plan` (chi lancia `start` approva il progetto congelato e la sua cartella). La sessione orfana è stata chiusa con `kill -INT` dopo aver verificato `native_calls: 0` e nessuna riserva pendente. |
| `micro-02` | `bounded_failure`, 3 round, 0 chiamate native | Il `claude` dell'host era 2.1.293; ogni tentativo finiva `request_rejected` ("Configured Read limits require Claude Code >=2.1.332"). **Corretto** nell'ambiente (2.1.332 privato, §8.3) e **`doctor` ora fallisce** con un client più vecchio e cerca sul `PATH` che useranno i job. |
| **`micro-03`** | **`completed`: M1 4/4, M2 8/8 (+M1), M3 12/12, un round, un tentativo per milestone** | 19 chiamate native, 113.618 token in ingresso / 26.392 in uscita, 7,5 min. Le tre milestone sono state accettate dal verificatore indipendente; il prodotto (145 righe in `textkit/`) è stato rieseguito a mano contro `hidden_tests`: 12 passati. L3 ha adottato un store (`v0001`, gate `accepted`). Nessun processo orfano dopo. |

Cosa dimostra la prova: file batch → piano → progetto congelato → backend `local` (python del venv dalla copia congelata del controller, percorsi host, oMLX diretto, niente relay) → sessione gestita con Headroom →
Claude CLI ristretto → verificatore indipendente → accettazione → L3, end to end, con `status` e `doctor` coerenti prima e dopo.
Cosa **non** dimostra: il ciclo di round con seed dal miglior checkpoint, il debito tecnico e `resume` nel profilo `project` (il modello ha passato tutto al primo colpo, quindi quei percorsi
sono girati solo offline), il backend `docker` per job `project` e un progetto con interfaccia grafica.

### 8.11 Spark Run 2D: riprendere Qwen4 con le classi di debito e Qwen3.6 da zero

Entrambi usano la cartella delle esecuzioni Spark esistente e il suo container attivo (backend `docker`, profilo `spark`) tramite lo strumento generico. Lanciali **uno alla volta**, dal tuo Terminale:
due batch non possono condividere oMLX (il controller lo richiede inattivo) e nulla di quanto segue deve partire mentre un altro worker batch è in esecuzione (`doctor` lo segnala). I file batch stanno accanto ai vecchi script:
`<root spark>/batch-qwen4-2.17.json` e `<root spark>/batch-qwen36-2.17.json` (riportati sotto per poterli adattare).

```bash
cd /Users/enricopapalini/LocalAI/kowalski-unified
SPARK=/Users/enricopapalini/LocalAI/runs/spark-staged-20261129T214829Z
```

**Uno script li esegue entrambi, uno dopo l'altro:** `$SPARK/run-spark-2.17-sequence.sh` (prima `--check`: guardie + `doctor`, non avvia nulla). Controlla che entrambi i file batch contengano `allow_classes: ["quality"]`, calcola l'impronta del codice (`llmstack`, `examples/three-loop`, `bin`, `docker`) e **rifiuta di avviare Qwen3.6 se il codice è cambiato da quando è partito Qwen4** (ogni batch congela una copia del repository alla preparazione, quindi "stesso codice" significa che nulla va modificato nel mezzo), rilancia `doctor` prima del secondo esperimento (un batch Qwen4 che finisce `blocked` può lasciare una sessione preservata: lo script si ferma lì invece di partire sopra), tiene sveglio il Mac con `caffeinate` e scrive il log in `$SPARK/sequence-2.17-<ora>.log`. Qwen3.6 parte anche se Qwen4 è finito `bounded_failure`: sono esperimenti indipendenti. I passi (0)–(2) qui sotto sono ciò che fa lo script e si possono eseguire a mano.

```bash
bash $SPARK/run-spark-2.17-sequence.sh --check     # solo guardie + doctor
bash $SPARK/run-spark-2.17-sequence.sh             # entrambi gli esperimenti (ore)
```

**(0) Verifica in sola lettura della nuova regola sulle prove reali del batch 32** (nessuna chiamata al modello): con i limiti predefiniti l'ultimo round di M6 viene rifiutato per la classe; con `quality` ammessa le stesse prove sono approvate.

```bash
env/bin/python - <<'CHECK_EOF'
import json
from llmstack.three_loop import debt
summary = json.load(open("/Users/enricopapalini/LocalAI/runs/spark-staged-20261129T214829Z/work/qwen4-offline-32-qwen4-m6-r5/M6/summary.json"))
stages = [f"M{n}" for n in range(1, 7)]
ids = debt.failing_ids(summary["final_verification"])
for allowed in ([], ["quality"]):
    limits = debt.limits_from({"max_total": 4, "allow_classes": allowed}, stages)
    print(allowed, debt.propose("M6", stages, summary, ["AC-4.7", "AC-5.10"], [{"failing": ids}], limits))
CHECK_EOF
```

Atteso: `[] (None, 'ineligible_class')` e `['quality'] ({'ids': [..., 'AC-6.14'], 'opened': ['AC-6.14'], ...}, None)`.

**(1) Qwen4: proseguire il batch 32 (M6) con `quality` ammessa.** Il nuovo batch (`qwen4-offline-33`) ri-verifica tutto ciò che il batch 32 aveva accettato (M1–M5, compresi i due debiti), imposta M6 dal miglior
checkpoint (81/84) e, se due round consecutivi finiscono con lo stesso insieme di fallimenti, chiude M6 come `accepted_with_debt` dopo il gate visivo (il gate di M6 non è mai girato finora e può ancora respingere).
Aspettati circa una o due ore; il miglior esito possibile è `completed_with_debt` (exit 3).

```bash
bin/three_loop_batch.bash doctor $SPARK/batch-qwen4-2.17.json
bin/three_loop_batch.bash resume $SPARK/batch-qwen4-2.17.json --from qwen4-offline-32          # attende il worker
bin/three_loop_batch.bash status $SPARK/batch-qwen4-2.17.json                                    # da un altro terminale
```

**(2) Qwen3.6-35B-A3B: l'intera serie Spark da zero** (prima lo smoke Wordfreq, poi M1–M6; nessun batch precedente riusato e libreria L3 vuota per questo modello). La prova parte esattamente come quella di Qwen4: **i file batch differiscono solo per l'identità del modello** (`label`, `api_model`, `target`), il prefisso del nome del batch e l'assenza di `reuse_wordfreq` (per Qwen3.6 non c'è un Wordfreq accettato da riusare). Contesto 65536, output 8192, 20 turni, thinking acceso con budget 4096 e stesso campionamento (temperatura 1,0) valgono per entrambi, quindi le due serie differiscono solo per il modello. (Le vecchie prove su Qwen3.6 usavano 49152 / 12 turni / 2048 / 0,6; per riprodurle modifica il blocco `model`.) La prima richiesta carica il modello e può richiedere un minuto.

**Cosa fa oMLX da solo per Qwen3.6 (non lo imposta Kowalski, e per Qwen4 non c'è).** oMLX tiene impostazioni per modello in `~/.omlx/model_settings.json`. Per `mlx-community--Qwen3.6-35B-A3B-4bit` oggi includono **DFlash acceso** (decodifica speculativa: un piccolo modello bozza, `z-lab/Qwen3.6-35B-A3B-DFlash`, propone token che il modello principale verifica; in linea di principio cambia la velocità, non le risposte) e **cache KV TurboQuant a 3 bit** (compressione con perdita della cache di attenzione, che *può* cambiare la qualità). Qwen4 non ha nessuna delle due. Kowalski non le avvia né le configura, e non le nasconde: le impostazioni native vengono lette prima del batch e congelate nel piano. Le due serie sono quindi "lo stesso harness", non "le stesse impostazioni del server". Per un confronto alla pari tra i modelli, disattiva quelle due in oMLX **prima** di partire (una modifica dopo la preparazione fa rifiutare la prosecuzione al batch); se vuoi poter dire che DFlash era attivo, conferma in `~/.omlx/logs/server.log` che il drafter sia stato agganciato e che la decodifica speculativa sia girata.
Il debito è acceso con `quality` ammessa, come per Qwen4, così le due serie sono confrontabili; per confrontare senza, togli `allow_classes` dal file (o usa `--debt off` per nessun debito).

```bash
bin/three_loop_batch.bash doctor $SPARK/batch-qwen36-2.17.json
bin/three_loop_batch.bash start  $SPARK/batch-qwen36-2.17.json                                   # crea qwen36-offline-01
bin/three_loop_batch.bash status $SPARK/batch-qwen36-2.17.json
# se si ferma (bounded_failure / blocked): vedi la sezione 9, poi
bin/three_loop_batch.bash resume $SPARK/batch-qwen36-2.17.json --from qwen36-offline-01 --max-rounds 5
```

Il file batch di Qwen3.6 (quello di Qwen4 differisce solo per `name_prefix` = `qwen4-offline`, l'identità del modello (`label`, `api_model`, `target`) e
`options.reuse_wordfreq` = `qwen4-offline-05`):

```json
{ "root": "<SPARK>", "profile": "spark", "execution": {"backend": "docker", "container": "kowalski-spark-staged-20261129"},
  "name_prefix": "qwen36-offline", "headroom": {"executable": "/work/headroom-runtime/bin/headroom"},
  "model": {"label": "qwen36", "api_model": "mlx-community--Qwen3.6-35B-A3B-4bit",
            "target": "~/.cache/huggingface/hub/models--mlx-community--Qwen3.6-35B-A3B-4bit/snapshots/38740b847e4cb78f352aba30aa41c76e08e6eb46",
            "api_key_file": "<file chiave oMLX>", "text_only": true, "sampling": {"temp": 1.0, "top_p": 0.95, "top_k": 20, "min_p": 0.0},
            "thinking": "on", "thinking_budget_tokens": 4096, "context_tokens": 65536, "output_tokens": 8192, "max_turns": 20},
  "options": {"max_rounds": 5, "debt": {"max_total": 4, "allow_classes": ["quality"]}} }
```

**(3) Qwen3.6: riprendere `qwen36-offline-01` dopo il blocco del gate visivo (2.18).** M1 aveva superato i 12 test; era malformata solo la revisione visiva di uno screenshot. Il file per la ripresa
`$SPARK/batch-qwen36-resume.json` ha `visual_retries: 2` e `reuse_wordfreq: "qwen36-offline-01"` (il Wordfreq accettato viene ri-verificato sulle sue prove congelate, non rieseguito);
nessuno stage di quel batch era accettato, quindi il nuovo batch (`qwen36-offline-02`) rifà M1 dall'inizio (circa 25 minuti) e poi prosegue con M2–M6. Gira sul codice attuale (2.18), diverso da quello
dell'esperimento Qwen4: dichiaralo nel confronto.

```bash
cd /Users/enricopapalini/LocalAI/kowalski-unified
SPARK=/Users/enricopapalini/LocalAI/runs/spark-staged-20261129T214829Z
bin/three_loop_batch.bash doctor $SPARK/batch-qwen36-resume.json
bin/three_loop_batch.bash resume $SPARK/batch-qwen36-resume.json --from qwen36-offline-01
bin/three_loop_batch.bash status $SPARK/batch-qwen36-resume.json
```

Se capita una risposta malformata ora viene conservata: guarda `qwen36-offline-02-qwen36-m1/M1-vision-review/*.json` → `malformed_attempts`.


**(4) Qwen3.6: proseguire `qwen36-offline-02` da M3 con il passo esplorativo (2.19).** Uno script esegue guardie, `doctor`, ripresa e `status`:
`$SPARK/run-qwen36-explore.sh` (prima `--check`, che non avvia nulla). Usa `$SPARK/batch-qwen36-explore.json`: stesso modello, campionamento (temperatura 1,0), contesto, turni, debito e
`visual_retries: 2` di `qwen36-offline-02`, più `engine_options.explore_after: 2`; il Wordfreq è ri-verificato da `qwen36-offline-01`. M1 e M2 sono ri-verificati e riusati; M3 riparte dal miglior checkpoint
(34/41, lo stato in cui i drone non sono ancora mossi). Cambia solo il passo esplorativo rispetto alla prova interrotta, quindi un cambio di comportamento è attribuibile a esso. Il nuovo batch è `qwen36-offline-03`.
oMLX e il container Docker devono essere attivi (`doctor` lo segnala).

```bash
bash $SPARK/run-qwen36-explore.sh --check
bash $SPARK/run-qwen36-explore.sh
```

A fine prova guarda `qwen36-offline-03-qwen36-m3*/M3/state.json` → `steps.M3.explorations` per vedere se, quando e con quale scambio la base si è spostata.


Registra gli esiti nel registro delle prove (in entrambe le versioni di questa guida).

---

## 9. Guida 3 — Continuare l'esecuzione dopo un errore

### 9.1 Regole che valgono sempre

1. **Mai** cancellare, riscrivere o riusare cartelle di run/batch: "Old evidence is never reused or reset". Ogni ripartenza crea un job/batch nuovo.
2. **Nessun replay automatico** di una richiesta nativa incerta: se un job è `uncertain`, lo si riparte deliberatamente (job nuovo), non lo si "sblocca".
3. I processi orfani (relay, sessione gestita) vengono **preservati** dal controller quando lo stato è incerto: fermarli è una decisione dell'operatore.
4. Il nome di un batch non si riusa; il wrapper sceglie il primo libero.

### 9.2 Diagnosi

Con il batch generico: `bin/three_loop_batch.bash status BATCH.json [--name <batch>]` (riassunto, ultimo job, errore e **prossimo passo suggerito**) e
`bin/three_loop_batch.bash doctor BATCH.json` (ambiente, oMLX, porte, **processi orfani**). Per il dettaglio:

```bash
R=<root>/work                                                   # la cartella work del batch file
python3 -c "import json;d=json.load(open('$R/<batch>/result.json'));print({k:v for k,v in d.items() if k not in('spark','wordfreq','project','metrics','l3')})"
tail -20 $R/<batch>/worker.log
cat  $R/<job>/loop-exit.json ; ls $R/<job>/                      # job = ultimo `last_stage.work`
tail -c 1500 $R/<job>/gateway.log
grep -v "MTP\|Cache phase\|prefix cache\|Prefix cache\|Reserved" ~/.omlx/logs/server.log | tail -30   # lato oMLX
```

Per le prove di un tentativo: `<job>/<stage>/episodes/<Mx>/attempt_NN/{prompt.md,transcript.jsonl,verify.json,executor.json,role-failure.json,gateway-events.jsonl}`
(nel profilo `project` lo stage è `project`). Riassunto comparativo di tutti i batch (sola lettura):
`env/bin/python -m llmstack.tools.summarize_three_loop_runs <root> --out <dir> [--until <batch>]`.

### 9.3 Stati e cosa fare

**Motore (`state.json`/`summary.json` del job):**

| Stato | Significato | Si può `resume`? | Azione |
|---|---|---|---|
| `running` | interrotto a metà | sì, se nessuna prenotazione nativa è pendente | `three-loop resume` |
| `learning_failed` | L3 non ha adottato la memoria | sì | `resume` |
| `completed` | tutte le milestone accettate | riverifica il prodotto | nulla da fare |
| `escalated` | milestone in stagnazione / senza edit / budget tentativi | no (terminale) | nuovo run seminato dal miglior checkpoint (§9.5) |
| `budget_exhausted` (429) | budget di tempo, chiamate o token finito | no (i budget sono congelati) | nuovo run con budget maggiori, seminato dal checkpoint |
| `uncertain` | richiesta nativa non conclusa / sessione avvelenata | no | riavvio deliberato della sessione (e di oMLX se serve), nuovo run dal checkpoint |
| `verification_failed` / `blocked` | errore del verificatore / integrità | no | leggere `summary.reason`, correggere la causa, nuovo run |

**Runner a batch (`result.json`):**

| `status` | Significato | Azione |
|---|---|---|
| `completed` | 6 stage accettati | fine |
| `completed_with_debt` (exit 3) | tutti accettati ma con debito aperto | decidere se accettarlo o ripagarlo (§9.7) |
| `bounded_failure` | uno stage ha esaurito i round | `RESUME_FROM=<batch>` (eventualmente `MAX_ROUNDS=5`), valutare il debito, analizzare il criterio bloccato |
| `blocked` | errore di infrastruttura/integrità (`error`) | vedi tabella sotto, poi `RESUME_FROM=<batch>` |
| `smoke_failed` | Wordfreq non passa | non si parte con Spark; correggere la causa |

### 9.4 Errori noti → azione

| `error` / sintomo | Causa | Cosa fare |
|---|---|---|
| `Host relay port 8766 is already occupied` | relay orfano di un batch precedente | `lsof -nP -iTCP:8766 -sTCP:LISTEN`; controlla `host-state-<job>/relay-state.json` (`status: idle`, `operation_id: null`) e poi `kill <pid>` |
| `Managed session is unowned, busy, or uncertain` / `Generation state is uncertain` | sessione avvelenata (richiesta nativa non conclusa o risposta non valida) | vedi 9.6: pulire gli orfani; se `relay-state.json` è `uncertain` con la **stessa** identità oMLX, il nuovo batch rifiuta di partire → riavviare oMLX (nuovo PID); poi `RESUME_FROM` |
| `Managed server exited during startup` / Docker non risponde | container giù dopo riavvio | avviare il container (`docker ps`); il runner controlla `check_container` |
| `Local HTTP 422/502 … Headroom` | risposta vuota o errore di Headroom nel probe del tool-gate o in una richiesta | leggere `state/<job>-<Mx>/logs/headroom-*.log`, `…-traffic.jsonl`; se zero chiamate native e nessuna prenotazione pendente, rilanciare con `RESUME_FROM` |
| `oMLX returned an error object (…)` | oMLX ha riportato un errore nel corpo (keepalive) non classificato | leggere `server.log`; resta fail-closed |
| `Acceptance inputs do not match the frozen job` | (corretto in 2.13+) ripresa di una ripresa | usare il controller attuale |
| `Frozen controller or fixture source changed` | un file congelato è stato toccato | non modificare mai `work/<batch>/source`; creare un batch nuovo |
| `Batch name already exists` | nome occupato | usare il nome automatico del wrapper |
| `Native settings changed after preparation` / `Native process changed` | oMLX riavviato o impostazioni cambiate dopo `prepare` | creare un batch nuovo (il `prepare` rilegge l'identità) |
| `Native server is not idle` | richiesta ancora in corso in oMLX | attendere o fermare deliberatamente il carico, poi nuovo batch |
| `duration_budget_low` | meno di 20 minuti di budget di tempo | il milestone si chiude pulito; nuovo round/batch |
| Stage bloccato con 1–2 criteri fissi | modello a corto di ipotesi | debito tecnico (§9.7); rotazione già attiva |
| `Visual review failed: Every visual check requires a Boolean …` / `Visual evidence does not match the frozen model and capture` | la risposta completa del revisore visivo per un'immagine non era un verdetto valido (batch `blocked`) | leggi `malformed_attempts` in `<job>/<Mx>-vision-review/<immagine>.json` (la 2.18 conserva il testo grezzo); se sembra sporadico, riprendi con `visual_retries` ≥ 1 (§3.6, §8.11) |

### 9.5 Continuare il modo A dopo `escalated` / `budget_exhausted` / `uncertain`

Il run non si può riprendere, ma il lavoro buono non va perso: **si semina un run nuovo con il miglior checkpoint.**

1. Individua il checkpoint: `run_dir/state.json → steps.<Mx>.best_snapshot` (e `best_workspace_sha`, `best_evidence`, `best_evidence_sha`).
2. Verifica l'integrità (hash dell'albero e dell'evidenza):

```bash
cd /Users/enricopapalini/LocalAI/kowalski-unified
env/bin/python - <<'E'
import json
from pathlib import Path
from llmstack.three_loop.reference.util import tree_hash, digest
run = Path("../runs/mio-progetto")                       # run_dir del run fermato
step = json.loads((run/"state.json").read_text())["steps"]["M3"]        # milestone fallita
snap = Path(step["best_snapshot"])
assert tree_hash(snap) == step["best_workspace_sha"], "snapshot alterato"
assert digest(json.loads(Path(step["best_evidence"]).read_text())) == step["best_evidence_sha"], "evidenza alterata"
print("ok", step["best_passed"], "/", step["total"], snap)
E
```

3. Crea una **copia** della cartella del progetto con `seed/` sostituito dallo snapshot (la cartella originale resta intatta), un `run_dir`
   **nuovo**, e (se serve) budget maggiori nella config comune. Il motore riverifica le milestone già accettate senza modifiche
   (`initial_workspace_verified`) e lavora solo sulla prima non accettata.
4. Riavvia la sessione (se era `uncertain`: stop deliberato → riavvio; riavvia oMLX se `relay-state.json` è `uncertain`), poi `three-loop check` e `three-loop run`.

### 9.6 Continuare il batch dopo un `blocked` (o un `bounded_failure`)

1. **Leggi** `result.json` (`error`, `last_stage`, `recovery`) e il log del job (9.2). Se il blocco è un problema di sessione, **non è un fallimento del lavoro**:
   i round già registrati e il round in corso conservano i loro checkpoint.
2. **Pulizia degli orfani** (`doctor` li elenca), dopo aver controllato che non abbiano operazioni pendenti. Backend `docker`:

```bash
lsof -nP -iTCP:8766 -sTCP:LISTEN                                       # relay orfano → kill <pid> se relay-state.json è idle
cat /Users/enricopapalini/LocalAI/runs/spark-staged-20261129T214829Z/host-state-<job>/relay-state.json
docker exec kowalski-spark-staged-20261129 ps -eo pid,etime,args | grep -i "llmstack\|headroom"
docker exec kowalski-spark-staged-20261129 kill -INT <pid llmstack serve>      # sessione gestita orfana; poi eventuale Headroom
```

   Backend `local`: nessun relay; cerca i processi `llmstack serve` / `headroom` rimasti (`ps aux | grep -i "llmstack serve\|headroom"`) e fermali con `kill -INT <pid>`.
3. Solo backend `docker`: se `relay-state.json` era `uncertain` **e** l'identità oMLX non è cambiata, il nuovo batch rifiuta di partire (`Unsettled native work`):
   verificare che oMLX sia inattivo e **riavviarlo deliberatamente** (nuovo PID).
4. **Rilancia** con il batch file: `bin/three_loop_batch.bash resume BATCH.json --from <batch> --max-rounds 5` (equivale a `start --resume-from`). La ripresa ricontrolla
   tutti gli stage/milestone accettati (anche con debito) con le prove del batch che li ha prodotti e riparte dal miglior checkpoint (round registrati +
   round interrotto, con controllo di hash). Profilo `project`: riparte dal checkpoint dell'ultimo job (o dal prodotto che porta il debito appena aperto).

(Facoltativo, sola lettura, profilo `spark`) per **simulare** la ripresa e vedere cosa verrà riusato:

```bash
cd /Users/enricopapalini/LocalAI/kowalski-unified
env/bin/python - <<'E'
from pathlib import Path
from llmstack.tools import run_three_loop_validation as r
w = r.Worker(Path('<root>/work/<batch>/manifest.json'))
w.plan["name"], w.plan["resume_from"] = "simulazione", {"batch": "<batch>"}
done, best = w.resume_state(next(m for m in w.plan["models"] if m["label"] == "qwen4"))
print([(o["stage"], o["status"], o["passed"], o["total"]) for o in done])
print(best and {k: str(best[k])[-60:] for k in ("passed", "total", "round", "snapshot")})
E
```

### 9.7 Gestire il debito tecnico

- **Quando scatta**: stesso insieme di test falliti alla fine di 2 round consecutivi (dentro il batch), ≤ `max_per_stage` nuovi, classe non strutturale, gate visivo superato.
- **Come si vede**: stage `accepted_with_debt` con `debt = {ids, opened, carried, basis, job_status}` in `result.json`; `step.debt` e `summary.debt` nel job.
- **Soglie**: `--debt-max-per-stage`, `--debt-max-total`, `--debt-min-stage`, `--debt-allow-class` (2.17); `--debt off` ripristina il comportamento precedente (stage fallito = fine della serie).
- **Il debito non è un successo**: l'esito finale è `completed_with_debt` (exit 3). Per chiuderlo davvero va ripagato (il test passa) oppure corretto a mano
  e verificato con il verificatore indipendente; un intervento manuale va registrato come tale e non come risultato del motore.
- Il debito non nasconde regressioni: un milestone viene accettato solo se **tutti gli altri** test passano e i criteri in debito falliscono ancora al checkpoint.

### 9.8 Quando smettere di insistere

Se dopo la rotazione i work item falliscono ancora tutti con tentativi *reali* (edit presenti, nessun guadagno) e le prove mostrano che il modello non
riesce a formulare ipotesi dal messaggio di errore, il limite è il modello o la progettazione dei test (§7.1 punto 5). Leve non ancora esaurite: messaggi di test più
informativi, `REASONING_TOKENS` più basso, `embed_workspace` (sperimentale), work item più piccoli; poi accettare `completed_with_debt` come risultato.

---

## 10. Appendice: mappa dei file e comandi utili

| File | Ruolo |
|---|---|
| `llmstack/three_loop/engine.py` | L2: milestone, tentativi, checkpoint, rotazione, waiver del debito, failure learning |
| `llmstack/three_loop/memory.py` | L3: dream, schema review, controllo spec, `recheck_seed`, `validate_store` |
| `llmstack/three_loop/l3_library.py` | Libreria L3 cross-run (append-only, hash chain) |
| `llmstack/three_loop/debt.py` | Policy del debito (soglie, `propose`) |
| `llmstack/three_loop/run_metrics.py`, `llmstack/tools/summarize_three_loop_runs.py` | Metriche e riepilogo archivio |
| `llmstack/three_loop/reference/{config,prompts,spec,verify}.py` | Configurazione, prompt, parser SPEC, verificatore (adattati da loopeng4aiagents, Apache-2.0; vedi `PROVENANCE.json`) |
| `llmstack/three_loop/{runner,commands,adapter,ledger,native_budget}.py` | Integrazione con la sessione gestita Kowalski, comandi `three-loop`, budget |
| `llmstack/tools/run_three_loop_validation.py` | Runner a batch (prepare/run, profili `spark`/`project`, backend `docker`/`local`, round, riprese, debito, gate visivo Spark) |
| `llmstack/tools/three_loop_batch.py`, `bin/three_loop_batch.bash` | CLI generica: batch file → piano; init/start/resume/status/doctor/discover/docker |
| `docker/three-loop/Dockerfile` | Template dell'immagine di esecuzione (backend `docker`) |
| `llmstack/m4/{common,protocol,gateway}.py`, `llmstack/omlx.py` | Gateway/adapter oMLX: `CompletedRejection`, retry su risposta vuota, storia del ragionamento |
| `examples/three-loop/micro-textkit/` | **Micro progetto** (3 milestone, 11 criteri, 12 test) con `batch.example.json`; soluzione di riferimento in `tests/three_loop/micro_reference/` |
| `examples/three-loop/wordfreq/` | Progetto d'esempio piccolo (3 milestone, 15 test) — modello per i test nascosti |
| `examples/three-loop/spark-run-2d/` | Esempio grande (6 milestone cumulative, verificatore browser, gate visivo); README con le sezioni 2.13/2.14/2.15; `batch.example.json` per il profilo `spark` |
| `QWEN4-VALIDATION-CHANGES.md` | Elenco tecnico delle modifiche per versione |
| `runs/spark-staged-…/{replay_qwen4_only.py,retry_qwen4_m1.sh,check_qwen4_settings.sh,LAYOUT.md}` | Script storici (sostituiti da `three_loop_batch`) e descrizione della cartella dei run (fuori dal repo) |

Comandi:

```bash
# test
env/bin/python -m pytest tests/three_loop -q -p no:cacheprovider
# modo A
bash bin/kowalski.bash three-loop check | run | status | resume
# modo B (batch generico)
bin/three_loop_batch.bash doctor|init|start|status BATCH.json ; bin/three_loop_batch.bash resume BATCH.json --from <batch>
bin/three_loop_batch.bash discover [--model ID --write-key] ; bin/three_loop_batch.bash docker BATCH.json [--apply build|run]
# archivio
env/bin/python -m llmstack.tools.summarize_three_loop_runs <runs_root> --out <dir> [--until <batch>]
```

Glossario rapido: **stage** = un job con milestone M1..Mk cumulative; **round** = nuovo tentativo di uno stage fallito (job nuovo); **work item** =
sotto-incarico di una milestone; **checkpoint** = miglior workspace verificato; **debito** = criteri tenuti falliti per decisione esplicita dell'operatore;
**fail-closed** = nel dubbio il controller si ferma e preserva le prove.

---

## Registro delle prove

| Data | Cosa | Esito |
|---|---|---|
| 2026-12-13 | Suite completa dopo la 2.16 e la correzione dei test dell'audit | 2865 test passati, nessun fallimento (profilo `project`, backend `local`/`docker`, CLI, esempio micro). |
| 2026-12-14 | Batch 32 (Spark, Qwen4, 2.15) terminato | M5 `accepted_with_debt` (62/64); M6 `bounded_failure` 81/84, solo AC-6.14 (`quality`, no debito) nuovo; §2.3. |
| 2026-12-14 | Prova dal vivo del batch generico su `textkit`, backend `local`, oMLX + Qwen4 | `micro-01` bloccato (approvazioni mancanti), `micro-02` fallito (Claude 2.1.293 < 2.1.332), **`micro-03` completato 12/12**; entrambe le cause corrette; §8.10. |
| 2026-12-14 | 2.17 implementata: `debt.allow_classes` | Test rosso-poi-verde per policy, validazione del piano, accettazione, `run_job` e CLI; quattro mutazioni (propose ignora l'opzione, controllo di classe rimosso, accettazione con limiti predefiniti, elenco dei mai-derogabili rimosso) sono tutte rilevate. Comandi per provarla in §8.11. |
| 2026-12-14 | Suite completa dopo le correzioni della prova dal vivo | 2872 passati, 5 saltati (nuovi test su approvazioni, versione di Claude, metriche; metriche dei job `project`). |
| 2026-12-14 | Suite completa dopo la 2.17 (classi di debito, controllo di Claude nel container) | 2891 passati, 5 saltati. |
| 2026-12-14 | **Spark, Qwen4: `qwen4-offline-01`** = ripresa del batch 32 con il codice 2.17 e `debt.allow_classes: ["quality"]` | **`completed_with_debt` (exit 3), 1,5 h.** M1–M5 riusati (M4, M5 con debito); M6 **`accepted_with_debt` 81/84**: due round da 3 tentativi, ogni tentativo 81/84 con **0 modifiche**, `turn_budget_no_edits`; stesso insieme di fallimenti (AC-4.7, AC-5.10, AC-6.14) alla fine di entrambi, quindi debito aperto per AC-6.14 (`quality`), gate visivo di M6 superato (5 chiamate, controllo negativo ok). Il modello non ha riparato nulla: il debito ha chiuso la serie, non ha reso corretto il prodotto. |
| 2026-12-14 | **Spark, Qwen3.6: `qwen36-offline-01`** (da zero, stesso codice e opzioni) | **`blocked` dopo 35 min.** Wordfreq 15/15 accettato; M1 12/12 accettato dal verificatore indipendente (2 tentativi, 7→12); poi il **gate visivo si è interrotto**: la risposta del revisore per `phone-title` non era un verdetto valido ("Every visual check requires a Boolean and a specific bounded observation"), l'aggregato si è fermato a 4 chiamate su 5 e il runner lo ha rifiutato (`Visual evidence does not match the frozen model and capture`). Fail-closed per progetto; nessun difetto del prodotto dimostrato. La risposta grezza non viene salvata. |
| 2026-12-14 | Replay isolato della revisione visiva fallita di Qwen3.6 (`/tmp/visual-diag`, fuori dal batch, nulla vi è stato scritto) | **Non riprodotto.** ~75 chiamate native con lo stesso prompt, il `visual-host-model.json` congelato e gli screenshot salvati: phone-title ×~40 (cache calda), l'intera sequenza di 5 chiamate ×3, 15 chiamate a cache fredda (numero di stage variato per invalidare il prefisso): **tutti verdetti validi**. Gli output non sono deterministici nemmeno a temperatura 0 (199–230 token). Conclusione: la risposta malformata originale (203 token) è stata un output raro e non riproducibile; il contenuto è ignoto perché la risposta grezza non viene salvata. Osservazione laterale: il report aggregato mostra un errore *secondario* ("Visual verdict schema or stage is invalid") che maschera quello vero, presente solo nel report della singola immagine. |
| 2026-12-14 | **2.18 implementata**: risposte visive malformate registrate e, a richiesta, ritentate (`visual_retries`) | Test rosso-poi-verde su tre livelli (singola revisione, aggregato, runner/CLI); sei mutazioni (retry su qualsiasi errore, finish_reason reso ritentabile, tentativi falliti non contati nell'usage, controllo sul numero di tentativi rimosso, runner che ignora i retry del piano, usage del runner senza tentativi falliti) tutte rilevate. Suite: 2938 passati, 5 saltati. |
| 2026-12-15 | **Spark, Qwen3.6: `qwen36-offline-02`** (ripresa di 01, 2.18, `visual_retries` 2; fermato dall'operatore in M3 round 4 dopo 5,4 h) | M1 accettato (4 tentativi, 10→12), M2 accettato (6 tentativi, 6→24); prima esecuzione in cui il gate visivo è passato per Qwen3.6 qui. **M3 non chiuso**: i round 1–3 sono finiti 29 → 34 → 34 su 41 (`attempt_budget_exhausted`, `attempt_budget_exhausted`, `stagnation`), round 4 interrotto (`uncertain`, connessione resettata allo spegnimento di oMLX). Analisi: il seed supera AC-3.7 e AC-3.17 solo perché i drone non vengono mai mossi (`stepTick` non chiama `releaseDrones`/`moveDrones`); ogni correzione vera espone bug nel movimento dei drone, perde quei due passaggi *protetti* e viene annullata (il miglior checkpoint non è mai migliorato dopo r2: 24 tentativi su 24 scartati in r2–r3). Qwen4 ha collegato tutto in una sola modifica coerente (31→36 senza regressioni). Inoltre 4 tentativi su 24 in M2/M3-r1 sono finiti `load_error` (errore di sintassi lasciato da una modifica) e questa prova usava temperatura 1,0 (le prove precedenti di Qwen3.6 usavano 0,6). |
| 2026-12-15 | **2.19 implementata**: passo esplorativo sul checkpoint (`explore_after`, impostato a 2 per la ripresa di Qwen3.6) | Test del motore rosso-poi-verde (16: spento = invariato, soglia, scambio pari, scambio sfavorevole, milestone precedente, uno per milestone, errore dell'esecutore, azzeramento dei contatori, validazione); sette mutazioni della regola tutte rilevate; testati anche piano e CLI. Suite: 2957 passati, 5 saltati. Script e file batch per la ripresa preparati (§8.11 passo 4). |
