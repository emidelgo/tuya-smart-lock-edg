# EDG 1.1.2 — installazione, collaudo e rollback

**Release candidate: non usare come unico sistema di sicurezza o sulla porta principale prima del collaudo.** I test offline simulano Home Assistant e il cloud; non dimostrano il comportamento del dispositivo fisico.

## 1. Pubblicazione su GitHub

Partire dal fork emidelgo/tuya-smart-lock-edg con la 1.1.0 già integrata in `main`. Conservare un backup del repository e della versione HA in uso. Questa patch è **incrementale dalla 1.1.0**, non dalla 1.0.3. Verificare che il working tree sia pulito e che il manifest riporti 1.1.0 prima di applicarla. Se il controllo fallisce, non forzare la patch.

```sh
git switch main
git pull --ff-only origin main
git status --short
git switch -c edg-1.1.2-rc
git apply --check /percorso/tuya-smart-lock-edg-1.1.2-incremental.patch
git apply /percorso/tuya-smart-lock-edg-1.1.2-incremental.patch
python -m unittest discover -s tests -v
git diff
git add -u
git add tests/test_state_persistence.py
git diff --cached
git commit -m "EDG 1.1.2 - State persistence and diagnostics"
git push -u origin edg-1.1.2-rc
```

Verifica che nessuna credenziale, log reale o file di configurazione sia nell'indice Git prima del commit. Apri una pull request verso il tuo fork, controlla i test GitHub Actions su Python 3.13 e 3.14 (se Actions è attivo), poi crea una prerelease GitHub con tag `v1.1.2` sul commit esatto dopo revisione e merge. I validatori HACS/hassfest sono sospesi: vedi [revisione](VALIDATOR-REVIEW.md). Non pubblicare una release stabile prima dei criteri della sezione 4.

## 2. Installazione HACS su ambiente di prova

- Conserva un backup cifrato di HA e della cartella `custom_components/tuya_smart_lock` precedente. Annota entità, automazioni e integrazioni coinvolte senza copiare segreti in GitHub.
- Disattiva le automazioni di apertura/chiusura e l'esposizione ad assistenti vocali. Mantieni sempre accesso fisico alternativo. Usa una serratura di prova o una porta aperta e una persona presente; non lasciare nessuno chiuso fuori.
- Il progetto originale e EDG condividono il dominio `tuya_smart_lock`: non installarli insieme. Se migri, rimuovi la gestione del repository originale da HACS e sostituisci solo il componente dopo il backup; evita di cancellare l'integrazione/config entry se vuoi conservare le impostazioni. Se HACS richiede rimozione del componente, verifica prima le conseguenze nella tua versione.
- HACS > menu a tre puntini > Custom repositories > `https://github.com/emidelgo/tuya-smart-lock-edg` > Integration > Add. Seleziona esplicitamente la prerelease pubblicata o, se non disponibile, installa manualmente il solo `custom_components/tuya_smart_lock` dallo ZIP verificato su ambiente di prova. Riavvia HA. Verifica la versione 1.1.2 in HACS o nel manifest effettivamente installato.
- Per configurazioni nuove: Impostazioni > Dispositivi e servizi > Aggiungi integrazione > Tuya Smart Lock. Usa un progetto Tuya dedicato e i permessi minimi. Non condividere Access ID, Access Secret, token, ticket o identificativi reali.

Riferimenti: https://hacs.dev/docs/faq/custom_repositories/ e https://www.hacs.dev/docs/use/repositories/type/integration/.

## 3. Checklist di collaudo

| Verifica | Esito richiesto | Esito reale |
|---|---|---|
| Avvio e riavvio HA | Nessun comando di apertura o chiusura spontaneo; stato iniziale non presunto | Da provare |
| Connessione cloud assente | Stato unknown/unavailable; recupero dopo ritorno rete; nessuna ripetizione automatica di un comando incerto | Da provare |
| Apertura volontaria, una volta, in presenza | Un comando richiesto; verifica fisica separata; nessun successo presunto | Da provare |
| Chiusura, se il modello la supporta | Movimento verificato fisicamente; nessuno stato locked presunto | Da provare |
| Auto-lock | Verifica fisica e confronto con HA: cronometra sblocco e blocco automatico, controlla che entrambi siano riportati quando il cloud li rende disponibili; nessun comando di chiusura aggiuntivo né stato locked inferito | Da provare |
| Azioni esterne tramite app/chiave | Confrontare rapporti cloud e posizione effettiva; non usare un rapporto vecchio come prova | Da provare |
| Dati vecchi/assenti | Rapporto valido invariato oltre 5 minuti; unknown se manca un rapporto utilizzabile o la lettura fallisce; dopo un comando serve un rapporto nuovo | Da provare |
| Rimozione/reload integrazione | Nessuna apertura; nessun callback residuo che invia comandi | Da provare |
| Quota Tuya | Controllare consumo reale per almeno 24 ore; polling nominale ogni 30 secondi, circa 2880 o più richieste al giorno per entità in condizioni normali | Da provare |
| Credenziali e log | Nessun secret, token, ticket nei log condivisi; backup protetto | Da provare |

Dopo un comando accettato, la prima lettura viene programmata dopo 1 secondo; le successive sono limitate e comprendono una verifica dopo la finestra auto-lock. Con un auto-lock di 3 secondi, gli offset nominali sono 1, 3, 4, 7 e 13 secondi, con arresto anticipato su un rapporto valido di blocco a partire da 4 secondi. I tempi delle richieste si aggiungono agli offset. Se Tuya non riporta uno sblocco breve, HA non può ricostruirlo. Il rapporto deve avere un timestamp valido e, dopo un comando, essere successivo al tentativo operativo e al rapporto precedente osservato; non serve che sia successivo alla risposta HTTP. L’auto-lock resta gestito esclusivamente dalla serratura.

Non simulare guasti durante un movimento fisico se potrebbe intrappolare persone. I test su comandi concorrenti, timeout e risposte malformate si fanno con mock o su banco controllato, non mediante apertura ripetuta di una porta in uso. Non riattivare automazioni che interpretano `unknown` o `unavailable` come porta chiusa.

### Verifica specifica della 1.1.2

Dopo un blocco automatico riportato da Tuya, non inviare altri comandi per almeno 10–15 minuti. Controlla in Strumenti per sviluppatori > Stati che `last_successful_read` si aggiorni, `last_reported_at` resti invariato se non ci sono nuovi eventi e lo stato non scada dopo 5 minuti. Se la lettura fallisce, lo stato diventa subito sconosciuto; dopo tre letture fallite consecutive l’entità già disponibile diventa non disponibile. Una lettura riuscita ripristina la disponibilità anche se non contiene uno stato valido. Un errore di trasporto durante un comando rende subito non disponibile l’entità, senza ripetere il comando. All’avvio senza comunicazione resta non disponibile.

Un vecchio rapporto bloccato può essere restituito dal cloud anche con dispositivo fisico offline. L’età del rapporto non è più un limite automatico: confrontare `last_reported_at` con l’ora corrente e usare una verifica indipendente quando la sicurezza lo richiede. Gli attributi sono diagnostici e non vanno usati da soli come prova di blocco. Non condividere identificativi o log contenenti credenziali. Il polling resta fisso a 30 secondi e non è stata aggiunta una schermata di opzioni.

## 4. Criteri per promuovere a stabile

- Test offline e hosted CI verdi su entrambe le versioni Python previste.
- Validazione HACS e hassfest completata con procedura di supply chain revisionata.
- Tutti i test rilevanti della checklist superati sul modello reale; stato cloud coerente con verifiche fisiche, quote sostenibili, rollback provato.
- Nessuna regressione funzionale critica, nessun comando inatteso. Documentare versione HA, HACS, categoria/modello e risultati senza dati sensibili. Se non passa, mantenere la prerelease e correggere il problema.

Il controllo di timestamp vale solo durante il processo corrente; lo stato cloud non costituisce una prova fisica indipendente. Il controllo remoto senza password rimane un rischio architetturale, come le credenziali locali di Home Assistant. La compatibilità minima dichiarata dal progetto upstream non è stata verificata.

## 5. Rollback

Disabilita automazioni e accessi remoti coinvolti; verifica di persona la posizione della serratura e l'accesso fisico. Ripristina la versione precedente da backup affidabile (o rimuovi/disabilita l'integrazione se nessuna versione precedente è ritenuta sicura), ripristina le impostazioni solo se necessario, riavvia HA e ripeti i controlli di avvio e stato. Non riattivare automaticamente comandi sospesi o ripetere aperture incerte. In caso di esposizione di credenziali revocale/ruotale nel cloud Tuya e controlla i registri di accesso.
