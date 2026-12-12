# oMLX: integrazione pronta per revisione, prova reale sospesa

> Documento storico del 29 novembre. L'integrazione successiva supporta
> sampling esplicito, reasoning attivabile/disattivabile e verifica three-loop
> con Wordfreq prima di Spark. Per il comportamento attuale e i comandi usare
> il [README](README.md#optional-three-loop-engine-wordfreq-and-spark-run-2d).
> I limiti e lo stato delle prove descritti sotto riguardano la prima versione.

Stato: 29 novembre 2026. Il codice implementa un backend oMLX esplicito, due
profili di contesto, configurazioni complete ripristinabili e monitoraggio
specifico per backend. **La configurazione attiva non è stata cambiata. Non sono
stati avviati oMLX, Qwen o Claude, né chiamati endpoint reali di inferenza o
tokenizzazione.** I test usano fixture e servizi sintetici.

## Cosa cambia

- [Registro](llmstack/models/registry.py) e [adattatore](llmstack/models/omlx.py):
  tipo `omlx`, endpoint `/v1` HTTP su loopback, `api_model` esplicito,
  autenticazione Bearer da file privato oppure `auth: none` esplicito.
- [Client oMLX](llmstack/omlx.py): scoperta autenticata, controllo delle
  impostazioni effettive, conteggio nativo e generazione sullo stesso modello.
- [Sessione](llmstack/m4/session.py) e [identità processo](llmstack/omlx_runtime.py):
  collegamento a un server già avviato, identificato da PID e tempo di creazione.
  Kowalski non avvia, adotta, riavvia o termina il processo esterno. Stop,
  errore, timeout e pulizia delle sessioni obsolete preservano questa proprietà.
- [Gateway](llmstack/m4/gateway.py) e [protocollo](llmstack/m4/protocol.py):
  conteggio e generazione condividono modello, messaggi, strumenti e opzioni
  thinking; conversazioni con risultati degli strumenti mancanti o incoerenti
  vengono rifiutate prima delle chiamate native.
- [Policy del contesto](llmstack/context_budget.py) e
  [launcher Claude](llmstack/m4/claude.py): finestra del client con riserva per
  compattazione, distinta dal limite effettivo del backend.
- [Controllo risorse](llmstack/workflows/resources.py): include l'albero del
  processo oMLX esterno senza contare due volte i PID condivisi. Un superamento
  ferma il collegamento Kowalski; non imposta limiti nell'allocatore oMLX e non
  interrompe una generazione che il server esterno stia ancora eseguendo.

## Proposta di configurazione

[OMLX-CONFIG-PREVIEW.json](OMLX-CONFIG-PREVIEW.json) contiene i valori prima/dopo,
il modello proposto e la policy risultante. È un documento di revisione;
l'unico file di configurazione rimane [llmstack_config.json](llmstack_config.json).

Il comando seguente produce solo una proposta, senza leggere la chiave, contattare
il server o caricare il modello:

```bash
env/bin/python -m llmstack.tools.configure_omlx --profile local-64g
```

La proposta usa:

- alias Kowalski `qwen38-mlx3-omlx`, identità API `qwen38-mlx3`;
- checkpoint locale [qwen38-mlx3](../qwen-bonsai-lab/models/qwen38-mlx3), repo
  `lukaskremla/Qwen3.8-27B-3bit-MLX-TextOnly`, revisione registrata
  `dc755c911a7716a1db15cd8df8bab46a9dcfffdc`;
- endpoint `http://127.0.0.1:8000/v1`; è un valore proposto, da confrontare con
  il servizio effettivo, non una scoperta della sua porta;
- chiave da `~/.config/local-llm/omlx.key`, file regolare privato, senza seguire
  link simbolici. La chiave non è inserita nella configurazione o nei log;
- `auto_probe: false`, avvio `serve`, ciclo automatico e modalità direct
  disabilitati; Headroom disabilitato per la prima verifica del contratto nativo;
- profilo esplicito `local-64g` e compattazione del client `auto`.

Su indicazione dell'utente è prevista una tolleranza esplicita del **10% sulla
soglia del processo nativo**, applicata tanto al controllo preliminare dei pesi
quanto al monitor RSS. Le configurazioni precedenti senza questo campo conservano
tolleranza zero. Totale RAM, riserva di sistema e limiti swap restano invariati.

Lo strumento accetta endpoint, identità API, percorso checkpoint e file chiave
espliciti. `--apply`, **non eseguito**, richiede sessione ferma, controlla le porte
gestite della configurazione precedente e della nuova, salva un backup privato
e aggiorna atomicamente la configurazione comune. Non avvia la prova.

## Switch completo e componenti

Il [gestore profili](llmstack/profiles.py) conserva nel solo file comune un
catalogo di configurazioni complete e lo snapshot precedente. Ogni attivazione
sostituisce tutti i campi runtime, incluso il registro modelli: nessun merge
lascia Headroom, contesto, budget o workflow del backend precedente. Il catalogo
dei profili resta disponibile; `back` scambia corrente e precedente, consentendo
anche il ritorno in avanti. Un'operazione senza cambiamenti non consuma il rollback.

Questa sequenza è documentazione per la revisione, **non è stata applicata**:

```bash
env/bin/llmstack profile save precedente
env/bin/python -m llmstack.tools.configure_omlx --profile local-64g --save-as omlx-64g --apply
env/bin/python -m llmstack.tools.configure_omlx --profile local-16g --save-as omlx-16g --apply
env/bin/llmstack profile list
env/bin/llmstack profile diff omlx-64g
env/bin/llmstack profile use omlx-64g
env/bin/llmstack profile use omlx-64g --apply
env/bin/llmstack profile back --apply
```

`save` salva lo stato corrente; `configure_omlx --save-as ... --apply` registra
la proposta senza attivarla. `use`, `back` e i toggle mostrano una proposta finché
non si specifica `--apply`. Il cambio è atomico, richiede sessione ferma e verifica
le porte gestite sia prima sia dopo. Il server oMLX esterno resta indipendente.
Anche i precedenti comandi per contesto, Direct, workflow e registro ora alimentano
lo stesso rollback. `model use` ripristina il profilo completo univoco associato
al modello; rifiuta passaggi oMLX senza un profilo completo o una precedente
configurazione recuperabile, e chiede un profilo esplicito quando più profili
selezionano lo stesso modello.

```bash
env/bin/llmstack component list
env/bin/llmstack component set headroom off
env/bin/llmstack component set headroom off --apply
env/bin/llmstack profile back --apply
```

I controlli coprono Headroom, dashboard automatica, probe iniziale, monitor risorse,
benchmark Direct, avvio del loop, modifiche agentiche, verifica, review e
compattazione. Sono flag con effetti distinti: disattivare l'avvio automatico
della dashboard non spegne la telemetria; Direct è il benchmark dedicato e non
il selettore degli esecutori del loop. Compattazione Claude e Headroom restano
separati. Thinking rimane obbligatoriamente spento nel contratto attuale;
conteggio del contesto, validazione strumenti e proprietà dei processi sono
invarianti. Le dipendenze mancanti vengono indicate, senza concedere implicitamente
permessi al workspace o al codice generato. I profili 16/64 e i workflow gestiti
richiedono il monitor risorse attivo.

## Dashboard adattata al backend

La [dashboard](llmstack/tools/dflash_dashboard.py) usa identità e policy registrate
all'avvio della sessione, distinguendole dalla configurazione ora sul disco.
Ogni nuovo evento include backend, PID e tempo di creazione. Eventi di un'altra
sessione, modello, configurazione o processo non contribuiscono alle misure.
Una vecchia sessione resta riconoscibile anche se il ripristino completo ha
rimosso il suo alias dal registro corrente; la dashboard non la dichiara pronta.

| Backend gestito | Fonte delle misure native | Log |
|---|---|---|
| DFlash, MLX, TurboQuant, Bonsai packed | Usage della risposta; tempi nativi non disponibili se non attestati | Nessun riuso del parser DFlash nel monitor gestito |
| llama.cpp IQ2 | Usage e `timings` del server, con millisecondi convertiti in secondi | Nessuna deduzione da log estranei |
| oMLX | Usage, durata prefill/generazione e velocità se pubblicate dalla risposta | Nessuna lettura di un log locale inventato per il server esterno |

Il tempo del gateway include conteggio e richiesta: non è TTFT né tempo di decode.
La dashboard espone la fonte dei contatori, policy/profilo, stato del processo
dashboard automatico, proprietà esterna di oMLX e budget nominale/tolleranza/soglia
effettiva. RAM di sistema, RSS e memoria GPU non vengono sommati o confusi.
I valori mancanti sono non disponibili; non vengono convertiti in zero.
La modalità legacy conserva i propri parser specifici, azzerando i campioni
quando cambia backend/modello.

## Contratto richiesto al server

La versione installata non è stata certificata. Il riferimento tecnico è il
[sorgente oMLX fissato al commit 158bfe2](https://github.com/jundot/omlx/tree/158bfe2949ceb271966c9acaa041e5493aef2cdf),
che si identifica come `0.8.5.dev1`; non è un'affermazione sulla versione locale.
La versione `0.7` usata negli esperimenti storici non offre il nuovo contratto
`/v1/tokenize`: il collegamento deve rifiutarla, senza conteggi approssimativi.

La classificazione statica del checkpoint richiesto è `llm` / `batched` nel
[classificatore verificato](https://github.com/jundot/omlx/blob/158bfe2949ceb271966c9acaa041e5493aef2cdf/omlx/model_discovery.py#L677):
il suo nome di architettura multimodale non comporta, da solo, un percorso VLM.
La corrispondenza del server effettivo sarà comunque richiesta tramite admin.

Prima del collegamento vengono usati soltanto GET:

1. `/openapi.json`: deve pubblicare `POST /v1/tokenize`.
2. `/health`: stato sano e `mcp: null`. Il server non deve aggiungere strumenti
   MCP alla richiesta di Kowalski.
3. `/admin/api/models`: identità univoca, percorso reale del checkpoint,
   tokenizer coincidente e impostazioni esplicite compatibili. Serve la
   **chiave principale**, poiché una sottochiave di sola inferenza non basta
   a verificare questo inventario. Kowalski non modifica impostazioni admin.
4. `/v1/models`: l'identità scelta deve essere pubblicata, senza sostituzioni
   con il modello predefinito.

I profili esposti dal server, LoRA, motori esterni, grammar guidate, thinking
budget, opzioni di template aggiuntive e troncamento dei risultati degli
strumenti sono fuori da questa prima integrazione. `max_tool_result_tokens`
deve risultare disabilitato. Le opzioni effettive e la loro precedenza vengono
verificate; un fingerprint rileva cambiamenti delle impostazioni nella sessione.

Per una richiesta autorizzata, il gateway usa `POST /v1/tokenize` con il prompt
completo. **Questo endpoint può caricare il modello** e perciò non viene chiamato
dal preflight locale. Il risultato deve includere gli ID dei token e un limite
effettivo `max_model_len` positivo e sufficiente per il profilo scelto.

Thinking è disabilitato esplicitamente (`enable_thinking: false`,
`preserve_thinking: false`) sia nel conteggio sia nella generazione. Output
reasoning inatteso, modello errato o differenza anche di un token rispetto a
`usage.prompt_tokens` bloccano la sessione, senza retry automatico.

Le selezioni `required` e di uno specifico strumento sono controllate dopo la
generazione; non sono dichiarate come decoding guidato. `none` rimuove le
definizioni da entrambe le richieste e impedisce di accettare chiamate. ID,
argomenti JSON, nomi pubblicati, risultati paralleli ed errori degli strumenti
passano attraverso le verifiche del bridge Anthropic/OpenAI. Nessuna riparazione
silenziosa o eliminazione di messaggi viene introdotta.

Un server esterno rimane modificabile fuori da Kowalski: i controlli prima e dopo
la generazione rilevano variazioni osservabili, ma non sono un lock transazionale
sul server. Un timeout non certifica cancellazione. Gli hash registrati attestano
i file locali di tokenizer/config/template, non tutti i pesi né l'identità
crittografica del modello già residente nel processo.

Un errore nativo incerto, compreso il timeout durante la tokenizzazione, blocca
nuove operazioni. Se Kowalski si ferma con una richiesta attiva, registra
l'incertezza. Il riaggancio allo stesso PID/tempo di creazione resta bloccato:
occorre riavviare deliberatamente il servizio oMLX esterno. Kowalski non lo
termina e non interpreta uno stop locale come cancellazione della richiesta.

## Contesto e capacità

| Parametro | Mac reale / `local-64g` | Obiettivo / `local-16g` |
|---|---:|---:|
| RAM di riferimento | 64 GiB | 16 GiB |
| Riserva sistema | 8 GiB | 4 GiB |
| Soglia nominale processo nativo | 50 GiB | 10 GiB |
| Tolleranza esplicita | 10% | 10% |
| Soglia effettiva processo nativo | 55 GiB | 11 GiB |
| Contesto backend proposto | 32.768 token | 8.192 token |
| Massimo output | 4.096 token | 2.048 token |
| Margine | 128 token | 128 token |
| Massimo input renderizzato a output pieno | 28.544 token | 6.016 token |
| Riserva aggiuntiva compattazione | 4.096 token | 2.048 token |
| Finestra dichiarata a Claude | 24.448 token | 3.968 token |

Il client usa il [contratto documentato per modelli personalizzati](https://code.claude.com/docs/en/model-config#correct-the-window-for-a-gateway-or-custom-model-id).
La compattazione del Claude effettivamente installato resta da verificare; la
finestra dichiarata è un'indicazione anticipata, non una garanzia. L'ammissione
finale resta `input nativo + output richiesto (entro il massimo) + margine <=
contesto`. Il gateway non taglia la conversazione per farla rientrare.

Il preflight locale ha rilevato **64 GiB fisici** e **11.771.374.457 byte di pesi
(10,96 GiB)**. Il profilo 64 passa i controlli preliminari; non certifica picco
RAM, cache KV, velocità o tenuta di una sessione agentica. La tolleranza del 10%
ammette i pesi anche nel preflight 16 GiB: 10,96 GiB rientrano negli 11 GiB
effettivi. Questo non dimostra che pesi, cache e carico agentico completo rientrino
nel profilo durante la prova. Il risultato sul Mac da 64 GiB non può valere come
superamento dell'obiettivo 16.
La dimensione deriva da `stat`, senza lettura o caricamento dei pesi.

## Verifica e passaggio successivo

La regressione completa ha prodotto **849 passati, 3 saltati, zero fallimenti**
in 113,83 secondi. I tre casi saltati sono combinazioni di backend alle quali
non si applicano verifiche specifiche del tokenizer MLX/Bonsai. Nessun test è
stato escluso mediante filtri. Il controllo diagnostico dell'editor non riporta
errori nei sorgenti e nei test modificati.

La copertura comprende [backend](tests/omlx/test_backend.py),
[gateway e protocollo pubblico](tests/omlx/test_gateway.py),
[lifecycle e memoria](tests/omlx/test_lifecycle.py),
[profili del contesto](tests/context_policy/test_context_policy.py),
[tolleranza RAM](tests/omlx/test_resource_tolerance.py),
[switch completi](tests/omlx/test_profiles.py),
[editor e rollback](tests/omlx/test_profile_editors.py),
[dashboard per backend](tests/dashboard/test_backend_capabilities.py),
[Headroom](tests/headroom_route/test_route.py) e workflow originali.
Tutte le prove del modello usano fixture, inclusi i servizi HTTP sintetici.

Sono stati corretti e ritestati anche gli impedimenti storici: i test Direct
usano il browser gestito da Playwright invece del percorso fisso Linux; il
wizard verifica l'alias corrente `dflash-qwen27b-dense`. Un errore intermittente
del canvas headless ha portato a usare rasterizzazione 2D software nel verificatore
e un controllo pixel nel doctor, mantenendo sandbox e verifiche del gioco.
Questo riguarda il browser dei test, non l'esecuzione Metal del modello.
I test del vecchio formato ora verificano sia gli stessi campi runtime sia
lo snapshot completo precedente aggiunto per il rollback.

Comando della regressione completa:

```bash
env/bin/python -m pytest -q -rs tests
```

Per eseguire anche i test storici sono state installate nell'ambiente di sviluppo
le dipendenze mancanti Jinja2, watchdog, HTTPX, Uvicorn e FastAPI. L'ambiente del
server oMLX e i checkpoint non sono stati modificati.

## Piano d'azione aggiornato: prove reali isolate

Regola per tutte le fasi: ogni errore riscontrato va riprodotto, corretto e
ritestato prima di passare alla fase successiva. Un retry riuscito da solo non
costituisce spiegazione di un fallimento intermittente.

1. **Concludere switch e dashboard.** Verificare full restore, toggle e loro
   dipendenze, tutti i backend e Headroom con fixture; completare la regressione
   senza nascondere i fallimenti storici. Lasciare configurazione attiva invariata.
2. **Revisione dell'utente.** Rendere disponibili patch, configurazioni proposte,
   risultati e limitazioni prima di chiamare tokenizzazione o inferenza reali.
3. **Preparare la copia isolata in container.** Clonare la revisione verificata
   in un volume/container dedicato. Questa directory attuale non contiene `.git`:
   prima identificare l'origine corretta o costruire, fuori da questa directory,
   uno snapshot versionato dei sorgenti verificati con manifest/hash e patch.
   Non usare il repository attuale come bind mount scrivibile. Escludere ambienti,
   chiavi, log, stato, risultati e checkpoint dal contesto di build. Workspace,
   configurazione di test, log e artefatti vivono nel volume isolato. Docker CLI è
   presente, ma il daemon non era raggiungibile durante la verifica preliminare;
   renderlo operativo prima della fase container.
4. **Collegare oMLX sul Mac con Metal attivo.** Il container esegue Kowalski e
   i piccoli workspace; il modello Qwen3.8 MLX 3-bit resta nel processo oMLX locale.
   Verificare versione, identità modello, tokenizer/template, autenticazione,
   impostazioni e attività Metal sul Mac. Il contratto attuale ammette loopback
   e verifica PID/tempo di creazione nello stesso host: un URL del Mac dentro
   il container non basta. Preparare e testare un trasporto esplicito verso
   l'host e un osservatore sul Mac per identità e memoria, senza trattare PID/RSS
   Linux del container come misure del server Metal. Non aggirare questi controlli
   con identità sintetiche. Non duplicare i pesi nel container o usare CPU fallback
   come prova di Metal.
5. **Eseguire esempi minimi, progressivamente.** Iniziare con profilo reale 64 GiB,
   Headroom spento e un caso di lettura; poi creare un file minimo verificabile,
   completare due task dipendenti con tool call e tool result, e un errore di
   strumento recuperabile. Usare verificatori deterministici separati dal workspace
   modificabile. Verificare selezione modello, conteggio, completamento del loop,
   stato del piano, assenza di retry nascosti, stop/detach e ripristino della
   configurazione. Per ogni caso conservare config/hash, transcript sanitizzato,
   esito, contatori nativi e memoria osservata sul Mac.
6. **Ripetere le combinazioni opzionali.** Solo dopo i casi base, confrontare
   Headroom acceso/spento, compattazione e profilo obiettivo 16 GiB. Applicare la
   tolleranza nativa del 10% senza aumentare la RAM totale o la riserva OS.
   Separare esplicitamente successo sul Mac 64 GiB e rispetto del budget 16 GiB;
   il container non simula prestazioni o memoria Metal di un Mac da 16 GiB.
7. **Stress test successivo.** Attendere le indicazioni dell'utente dopo che gli
   esempi minimi sono risultati stabili. Nessun carico di stress è avviato in
   questa fase. L'accettazione completa includerà anche conteggi al limite,
   risultati strumenti lunghi e compattazione multi-turno, secondo il carico
   concordato.

Nessun risultato reale viene anticipato dal superamento dei test sintetici.

Riferimenti del contratto: [schema tokenize](https://github.com/jundot/omlx/blob/158bfe2949ceb271966c9acaa041e5493aef2cdf/omlx/api/openai_models.py#L608),
[implementazione tokenize](https://github.com/jundot/omlx/blob/158bfe2949ceb271966c9acaa041e5493aef2cdf/omlx/server.py#L8518),
[inventario amministrativo](https://github.com/jundot/omlx/blob/158bfe2949ceb271966c9acaa041e5493aef2cdf/omlx/admin/routes.py#L2515),
[impostazioni del modello](https://github.com/jundot/omlx/blob/158bfe2949ceb271966c9acaa041e5493aef2cdf/omlx/model_settings.py#L463).
