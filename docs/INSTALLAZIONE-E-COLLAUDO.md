# EDG 1.1.0 — installazione, collaudo e rollback

**Release candidate: non usare come unico sistema di sicurezza o sulla porta principale prima del collaudo.** I test offline simulano Home Assistant e il cloud; non dimostrano il comportamento del dispositivo fisico.

## 1. Pubblicazione su GitHub

Partire dal fork emidelgo/tuya-smart-lock-edg. Scaricare e conservare un backup del repository e della versione HA in uso. Usare un ramo dedicato (es. `edg-1.1.0-rc`). La patch cumulativa si applica al repository originale fornito (versione 1.0.3), non sopra 1.0.6. Se hai già applicato modifiche, usa lo ZIP e confronta i file prima di sostituirli. Elimina i due vecchi workflow `.github/workflows/hassfest.yaml` e `.github/workflows/validate.yaml`: nello ZIP aggiornato esistono solo come esempi non eseguibili sotto `docs/`. Non eliminare la cartella `.git` o file personali.

```sh
git clone https://github.com/emidelgo/tuya-smart-lock-edg.git
cd tuya-smart-lock-edg
git switch -c edg-1.1.0-rc
git apply --check /percorso/tuya-smart-lock-edg-1.1.0-cumulative.patch
git apply /percorso/tuya-smart-lock-edg-1.1.0-cumulative.patch
python -m unittest discover -s tests -v
git status --short
git diff
git add -A
git diff --cached --stat
git diff --cached
git commit -m "EDG 1.1.0 release candidate"
git push -u origin edg-1.1.0-rc
```

Verifica che nessuna credenziale, log reale o file di configurazione sia nell'indice Git prima del commit. Apri una pull request e controlla i test GitHub Actions su Python 3.13 e 3.14 (se Actions è attivo sul fork). I validatori HACS/hassfest sono sospesi: vedi [revisione](VALIDATOR-REVIEW.md). Dopo revisione e merge, puoi creare una prerelease GitHub con tag `v1.1.0-rc.1` sul commit esatto (manifest 1.1.0), non una release stabile. Non pubblicare una release stabile prima dei criteri della sezione 4.

## 2. Installazione HACS su ambiente di prova

- Conserva un backup cifrato di HA e della cartella `custom_components/tuya_smart_lock` precedente. Annota entità, automazioni e integrazioni coinvolte senza copiare segreti in GitHub.
- Disattiva le automazioni di apertura/chiusura e l'esposizione ad assistenti vocali. Mantieni sempre accesso fisico alternativo. Usa una serratura di prova o una porta aperta e una persona presente; non lasciare nessuno chiuso fuori.
- Il progetto originale e EDG condividono il dominio `tuya_smart_lock`: non installarli insieme. Se migri, rimuovi la gestione del repository originale da HACS e sostituisci solo il componente dopo il backup; evita di cancellare l'integrazione/config entry se vuoi conservare le impostazioni. Se HACS richiede rimozione del componente, verifica prima le conseguenze nella tua versione.
- HACS > menu a tre puntini > Custom repositories > `https://github.com/emidelgo/tuya-smart-lock-edg` > Integration > Add. Seleziona esplicitamente la prerelease pubblicata o, se non disponibile, installa manualmente il solo `custom_components/tuya_smart_lock` dallo ZIP verificato su ambiente di prova. Riavvia HA. Verifica la versione 1.1.0 in HACS o nel manifest effettivamente installato.
- Per configurazioni nuove: Impostazioni > Dispositivi e servizi > Aggiungi integrazione > Tuya Smart Lock. Usa un progetto Tuya dedicato e i permessi minimi. Non condividere Access ID, Access Secret, token, ticket o identificativi reali.

Riferimenti: https://hacs.dev/docs/faq/custom_repositories/ e https://www.hacs.dev/docs/use/repositories/type/integration/.

## 3. Checklist di collaudo

| Verifica | Esito richiesto | Esito reale |
|---|---|---|
| Avvio e riavvio HA | Nessun comando di apertura o chiusura spontaneo; stato iniziale non presunto | Da provare |
| Connessione cloud assente | Stato unknown/unavailable; recupero dopo ritorno rete; nessuna ripetizione automatica di un comando incerto | Da provare |
| Apertura volontaria, una volta, in presenza | Un comando richiesto; verifica fisica separata; nessun successo presunto | Da provare |
| Chiusura, se il modello la supporta | Movimento verificato fisicamente; nessuno stato locked presunto | Da provare |
| Auto-lock | Verifica fisica e confronto con HA; nessun locked inferito dalla sola impostazione | Da provare |
| Azioni esterne tramite app/chiave | Confrontare rapporti cloud e posizione effettiva; non usare un rapporto vecchio come prova | Da provare |
| Dati vecchi/assenti | Unknown dopo scadenza del dato e successivo polling, non locked presunto | Da provare |
| Rimozione/reload integrazione | Nessuna apertura; nessun callback residuo che invia comandi | Da provare |
| Quota Tuya | Controllare consumo reale per almeno 24 ore; polling nominale ogni minuto, >=1440 letture al giorno per entità in condizioni normali | Da provare |
| Credenziali e log | Nessun secret, token, ticket nei log condivisi; backup protetto | Da provare |

Non simulare guasti durante un movimento fisico se potrebbe intrappolare persone. I test su comandi concorrenti, timeout e risposte malformate si fanno con mock o su banco controllato, non mediante apertura ripetuta di una porta in uso. Non riattivare automazioni che interpretano `unknown` o `unavailable` come porta chiusa.

## 4. Criteri per promuovere a stabile

- Test offline e hosted CI verdi su entrambe le versioni Python previste.
- Validazione HACS e hassfest completata con procedura di supply chain revisionata.
- Tutti i test rilevanti della checklist superati sul modello reale; stato cloud coerente con verifiche fisiche, quote sostenibili, rollback provato.
- Nessuna regressione funzionale critica, nessun comando inatteso. Documentare versione HA, HACS, categoria/modello e risultati senza dati sensibili. Se non passa, mantenere la prerelease e correggere il problema.

Il controllo di timestamp vale solo durante il processo corrente; lo stato cloud non costituisce una prova fisica indipendente. Il controllo remoto senza password rimane un rischio architetturale, come le credenziali locali di Home Assistant. La compatibilità minima dichiarata dal progetto upstream non è stata verificata.

## 5. Rollback

Disabilita automazioni e accessi remoti coinvolti; verifica di persona la posizione della serratura e l'accesso fisico. Ripristina la versione precedente da backup affidabile (o rimuovi/disabilita l'integrazione se nessuna versione precedente è ritenuta sicura), ripristina le impostazioni solo se necessario, riavvia HA e ripeti i controlli di avvio e stato. Non riattivare automaticamente comandi sospesi o ripetere aperture incerte. In caso di esposizione di credenziali revocale/ruotale nel cloud Tuya e controlla i registri di accesso.
