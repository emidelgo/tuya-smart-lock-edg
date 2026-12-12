# EDG 1.2.0 - Collaudo Cloud Push (release candidate)

## Prima di aggiornare

- Questa e' una release candidata. Conservare una chiave o un accesso fisico alternativo. Non usare l'entita' come unico riscontro per l'allarme o la sicurezza della porta.
- Eseguire un backup cifrato di Home Assistant; non condividere i file di configurazione o i log grezzi. Conservare la versione 1.1.2 (o la versione effettivamente funzionante) per un rollback.
- Il dominio `tuya_smart_lock` e le credenziali esistenti sono invariati. La nuova opzione push e' disattivata per impostazione predefinita.
- Nuova dipendenza di runtime: `pulsar-client==3.13.0` (installata da HA anche con push disattivato). La libreria `cryptography` e' gia' una dipendenza di HA; non la vincoliamo a una seconda versione. Il client Pulsar pubblica wheel CPython 3.13/3.14 Linux x86_64 e ARM64, anche musllinux; l'installazione effettiva non e' stata verificata. Se la dipendenza non e' installabile, tornare alla 1.1.2.

## Tuya Developer Platform

1. Aprire il progetto cloud usato da EDG, scheda Message Service.
2. Lasciare la crittografia AES-GCM. Il candidato non accetta ECB o messaggi non autenticati.
3. Nella scheda Production Environment creare o modificare le regole, rilasciarle (Release Rule) e abilitarle. Selezionare `devicePropertyMessage` (protocollo 1000), `deviceOnline` e `deviceOffline` (1001). Se disponibili, filtrare solo gli ID dei dispositivi gestiti da EDG. Non modificare regole necessarie ad altri servizi. I protocolli legacy 4/20 sono ignorati dal client.
4. Rimuovere la serratura dall'elenco Test Device: finche' e' in test, le notifiche non arrivano all'ambiente di produzione. Non consumare il topic di test con EDG.
5. In Subscription Management verificare che esista la sottoscrizione predefinita di produzione `<Access ID>-sub` (topic `persistent://<Access ID>/out/event`). Il candidato usa questa, non crea sottoscrizioni aggiuntive e non modifica il progetto via API. Non usare se un altro consumer dipende dalla stessa sottoscrizione: i messaggi possono essere distribuiti tra consumer e vengono confermati (ACK), anche quelli non destinati a EDG. Preferire un progetto dedicato alle serrature EDG. Non cancellare altre sottoscrizioni.
6. Verificare che il centro dati corrisponda alla regione configurata in EDG. Supporto sperimentale per Central Europe, Western America, China, India e Singapore, secondo gli endpoint Pulsar documentati; Western Europe ed Eastern America rimangono in polling perche' i rispettivi endpoint nativi non sono stati verificati. La porta in uscita e' TCP 7285; non aprire porte in ingresso, non disabilitare TLS.

## Pubblicazione su GitHub e installazione

Da un checkout pulito di `main` corrispondente alla 1.1.2, usare la patch `tuya-smart-lock-edg-1.2.0-from-1.1.2.patch`. Se la 1.1.2 non e' stata integrata e si usa ancora la 1.1.1, usare invece quella dalla 1.1.1. Controllare `custom_components/tuya_smart_lock/manifest.json` prima di procedere. Non applicare entrambe.

```bash
git switch main
git pull --ff-only origin main
git status --short
git switch -c edg-1.2.0-rc
git apply --check ../../tuya-smart-lock-edg-1.2.0-from-1.1.2.patch
git apply ../../tuya-smart-lock-edg-1.2.0-from-1.1.2.patch
python -m unittest discover -s tests -v
git diff --stat
git status --short
```

La suite usa stub di HA e Pulsar; i cinque test AES-GCM vengono eseguiti solo se `cryptography` e' installato nell'ambiente Python. Niente credenziali reali per i test. Se i test passano, esaminare le modifiche, verificare che non ci siano file con segreti e fare lo staging dei soli file previsti:

```bash
git branch --show-current
git add custom_components tests docs README.md CHANGELOG-EDG.md
git diff --cached --stat
git commit -m "EDG 1.2.0 - Experimental cloud push"
git push -u origin edg-1.2.0-rc
```

Creare PR verso `main` del proprio fork, attendere i controlli, effettuare merge e pubblicare `v1.2.0` come prerelease. Installare la versione da HACS e riavviare HA. In **Impostazioni > Dispositivi e servizi > Tuya Smart Lock > Configura**, attivare **Abilita notifiche push Tuya sperimentali**. Non serve reinserire le credenziali. Il cambio di opzione ricarica l'integrazione.

## Diagnostica e prove controllate

In Strumenti per sviluppatori > Stati, selezionare la serratura e leggere:

- `push_status: disabled`: opzione disattivata o regione non supportata.
- `push_status: fallback`: push abilitato ma broker disconnesso; le letture REST restano ogni 30 secondi.
- `push_status: awaiting_report`: collegamento stabilito ma non ancora ricevuto un rapporto motor valido nella sessione attuale, oppure dispositivo offline/rapporto contraddittorio. Continua il polling.
- `push_status: active`: almeno un evento motor valido e connessione attiva; non si inviano GET ordinari ogni 30 secondi. Il timer HA resta attivo per il fallback e una sincronizzazione REST circa ogni ora. La connessione non dimostra che il broker continui a inoltrare tutti gli eventi.
- `last_push_at`: ricezione dell'ultimo rapporto motor accettato (UTC); `last_reported_at`: timestamp del rapporto; `last_successful_read`: ultima lettura REST riuscita.
- `last_read_status: push_reported`: stato derivato dal messaggio push; puo' cambiare dopo una sincronizzazione REST.

Prove: con accesso fisico alternativo e serratura sotto osservazione, sbloccare tramite Smart Life e verificare lo stato sbloccato e il successivo auto-lock senza inviare altri comandi. Ripetere dopo 10 minuti di inattivita', poi con tastierino/impronta, se disponibili, e con HA. Il tuo log di test mostra `lock_motor_state: true` (sbloccata), seguito da `false` (bloccata) circa otto secondi dopo; questi sono rapporti cloud, non una conferma fisica indipendente. Controllare che `last_push_at` cambi e `last_successful_read` rimanga stabile tra gli eventi. Una lettura REST iniziale o di risincronizzazione e' normale.

Per comandi da HA, se push attivo, e' prevista una lettura di sicurezza (sola lettura) dopo auto-lock + 4 s per sblocco, oppure dopo 15 s per blocco, salvo conferme push sufficienti. Se push non attivo rimangono le verifiche adattive della 1.1.2. Nessun comando di chiusura/apertura generato dagli eventi.

Simulare la perdita del solo canale push in modo controllato (non disattivare la serratura o il suo accesso fisico): deve comparire fallback e deve riprendere la lettura REST. Dopo la riconnessione, serve un nuovo evento motor valido prima di sospendere di nuovo il polling. Se un messaggio non puo' essere autenticato/decifrato, il client torna in fallback e ritenta la connessione con backoff. Non cambiare la crittografia o abbassare le protezioni TLS per farlo funzionare.

Se resta `awaiting_report`, verificare prima le regole di produzione, la rimozione dall'ambiente di test e l'inoltro dei rapporti del motore. Se resta `fallback`, consultare i registri HA per `Tuya push unavailable` o `Push message could not be authenticated or decoded`, oscurando eventuali dati identificativi. Controllare data center, TLS, libreria, sottoscrizione, permessi, orologio di HA, eventuali limiti di servizio. Alcuni broker possono non essere compatibili con le impostazioni TLS rigorose: mantenere il fallback e diagnosticare, non aggirare le verifiche.

## Rollback

Disabilitare l'opzione push per tornare alla logica di polling. Se HA non riesce a caricare il componente per problemi di dipendenza o compatibilita', reinstallare la release funzionante precedente tramite HACS (o ripristinare il backup), riavviare HA e verificare fisicamente lo stato. Non serve rimuovere/reinserire l'integrazione salvo necessità documentata. Disabilitare le regole di produzione aggiunte solo se nessun altro servizio le usa.

## Limiti e fonti tecniche

- Tutti i test locali sono offline; native Pulsar non installato nell'ambiente di sviluppo. L'autenticazione auth1, la connessione al broker reale, TLS, compatibilita' HA/HACS, l'installazione della wheel e la ricezione in produzione devono essere collaudati. La libreria Pulsar e le sue dipendenze native non sono oggetto di audit completo. CI mantiene i test standard-library e salta i test crittografici se cryptography non e' presente.
- Per evitare messaggi in arretrato scambiati per attuali, si accettano eventi solo successivi alla connessione corrente (e non piu' vecchi di 120 secondi al momento della ricezione). Il criterio e' conservativo; un evento realmente avvenuto durante una riconnessione puo' essere ignorato e recuperato tramite REST. Gli eventi con timestamp futuro sono ignorati. L'orologio deve essere sincronizzato. I duplicati e i rapporti obsoleti vengono filtrati; contraddizioni allo stesso timestamp invalidano lo stato. L'ora della sincronizzazione REST e' un limite scelto per il candidato, non una garanzia di latenza.
- Un broker connesso non prova che la serratura sia online o che tutte le notifiche siano consegnate; l'ultimo dato del cloud puo' essere vecchio. Se il flusso smette di produrre eventi senza disconnessione, la verifica oraria e' il limite nominale di rilevamento tramite REST, se il cloud rende disponibile un dato piu' recente. Un evento offline non prova la posizione del motore.
- Tuya: https://developer.tuya.com/en/docs/iot/manage-messages?id=Ka49p7loog3ze
- Formato: https://developer.tuya.com/en/docs/iot/message-type?id=Kavqerli65a1u
- Firma e decifratura: https://developer.tuya.com/en/docs/iot/sign?id=Kavqdhsoc03yr
- SDK nativo: https://github.com/tuya/tuya-pulsar-sdk-python (mq_authentication.py, message_util.py, consumer_example.py). La verifica dei certificati viene mantenuta obbligatoria, a differenza dell'esempio.
- Client: https://pypi.org/project/pulsar-client/3.13.0/
