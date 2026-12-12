# Skrivfunktioner med dry run och separat godkännande

Den här utbyggnaden anropar Google Ads direkt från din egen server. Synter eller
någon annan annonsmellanhand används inte. Claude får informationen som verktygen
returnerar. Godkännandesidan och lagringen ligger i ditt Google Cloud-projekt.

## Funktioner

| Verktyg | Resultat av förhandsgranskning |
| --- | --- |
| `writes_policy_status` | Visar om konfigurationen är klar, utan hemligheter. |
| `writes_preview_pause` | Validerar pausning av en kampanj. |
| `writes_preview_budget` | Validerar ändring av en egen, daglig kampanjbudget. Delade budgetar blockeras. |
| `writes_preview_create_paused_search` | Validerar en **tom, pausad** sökkampanj och en separat budget. Inga annonser, sökord, annonsgrupper eller geografiska inställningar skapas. |
| `writes_preview_shared_negatives` | Lägger till negativa sökord i en delad lista och kopplar valda sökkampanjer. Ange befintligt list-ID och utelämna sökorden för att enbart koppla listan. |
| `writes_preview_keyword_match` | Skapar en ersättare med ny matchningstyp och pausar originalet. Om rätt variant redan är aktiv i samma annonsgrupp, ange dess ID i `keep_existing_criterion_id` för att behålla den och enbart pausa originalet. |
| `writes_preview_add_keywords` | Lägger till positiva sökord i en befintlig sökannonsgrupp. Ange matchningstyp och välj aktiva eller pausade sökord. Befintliga varianter hoppas över och nya sökord använder annonsgruppens budinställningar. |
| `writes_preview_search_bidding` | Byter till manuell CPC eller Maximera klick med maxbud, justerar mobilbudet på kampanjnivå eller kombinerar åtgärderna i ett förslag. Manuell CPC sätter gruppbuden och sänker sökordsbud över valt belopp. Förhandsvisningen visar befintliga mobilundantag på gruppnivå. |
| `writes_preview_search_partners` | Slår på eller av Googles sökpartners för en befintlig sökkampanj efter godkännande. |
| `writes_reconcile_search_edit` | Kontrollerar ett osäkert utfall för dessa ändringar genom att läsa aktuella inställningar. |
| `writes_preview_create_search_campaign` | Validerar ett komplett paket: pausad sökkampanj, budget, datum, geografi/språk, annonsgrupper, sökord, negativa sökord, responsiva sökannonser, webbplatslänkar, informationstillägg och valda konverteringar. Se [kampanjbyggaren](search-campaign-builder.md). |
| `writes_preview_create_pmax_campaign` | Validerar en pausad standardkampanj med en tillgångsgrupp, texter, valda medietillgångar och konverteringsmål. Se [PMax-byggaren](pmax-campaign-builder.md). |
| `writes_reconcile_pmax_plan` | Läser tillbaka befintliga PMax-resurser och släpper planens skrivlås vid verifierad avstämning. |
| `writes_preview_activation` | Validerar separat aktivering av en pausad kampanj, om kontopolicyn tillåter aktivering. |
| `writes_execute_approved_plan` | Genomför endast ett separat godkänt, oförändrat förslag en gång. |
| `writes_plan_status` | Visar den inloggade användarens förslag och resultat. |

Det finns inga verktyg för att godkänna, radera resurser eller skicka godtyckliga
API-operationer. Status för nya kampanjer är hårdkodad till `PAUSED`.

## Två lägen

`GOOGLE_ADS_MCP_WRITE_MODE=dry_run` är standard, även om variabeln saknas.
Alla förhandsgranskningar använder Googles `validate_only=True`. Inga Google Ads-
objekt skapas eller ändras, inga godkännanden sparas och genomförande blockeras.

`GOOGLE_ADS_MCP_WRITE_MODE=approval_required` låter förhandsgranskningen spara ett
30 minuter giltigt förslag **efter** godkänd Google-validering. Det returnerar en
länk till `/approvals/<plan-id>`. Du öppnar länken själv, granskar kontot och
före/efter, och skriver GODKÄNN. Därefter kan Claude genomföra förslaget. Servern
validerar igen, kontrollerar att tillståndet inte ändrats, tar ett beständigt lås,
skickar godkända ändringar och läser tillbaka resultatet. Den kompletta
kampanjbyggaren använder två steg: atomiskt skapande, följt av kampanjens
konverteringsmål. Kampanjen är pausad under båda stegen. Målkonfigurationen kan
valideras mot Google först när kampanjens målobjekt har skapats av Google.

## Konfigurera Cloud Run

Den uppdaterade Dockerfilen installerar Firestore-stödet. Behåll nuvarande
OAuth-inställningar, `GOOGLE_ADS_MCP_BASE_URL`, port och containerkommando.

### Flera kundkonton via MCC

För en gemensam gräns för kundkontona under ett MCC kan du använda
`GOOGLE_ADS_MCP_WRITE_MANAGERS` i stället för att lista varje kundkonto.
Exemplet använder ett **fiktivt MCC-nummer**, som måste ersättas med det riktiga:

```json
{"2222222222":{"currency":"SEK","max_daily_budget_micros":1000000000,"allow_activation":true}}
```

Sätt samtidigt `GOOGLE_ADS_MCP_WRITE_ACCOUNTS` till `{}` om ni inte behöver
undantag per kund. I varje verktygsanrop anges kundkontot som `customer_id` och
det konfigurerade MCC-numret som `login_customer_id`. Servern kontrollerar live
att kunden är ett aktivt annonskonto under detta MCC, även via underförvaltare,
både vid förhandsgranskning och före genomförande. Ett bortkopplat konto blockeras.
Googles inloggade användare måste också ha åtkomst och rätt att göra ändringen.
Läsverktygen begränsas inte av den här skrivpolicyn.

En SEK-policy gäller bara SEK-konton. Konton med annan valuta blockeras tills de
får en egen policy i `GOOGLE_ADS_MCP_WRITE_ACCOUNTS`. Explicita kundpolicyer har
företräde framför MCC-policyn. Det går att konfigurera flera MCC:n, var och en
med sin egen policy. Varje förslag och godkännande gäller fortfarande exakt ett
kundkonto. Nya kampanjer skapas alltid pausade.

`customers_list_accessible_customers` listar direkt åtkomliga konton; underkonton
hittas genom att fråga `customer_client` på MCC-kontot. Se
[Googles kontohierarki](https://developers.google.com/google-ads/api/docs/account-management/get-account-hierarchy).

### Drift och separat godkännande

1. Ställ först in `GOOGLE_ADS_MCP_WRITE_MODE` till `dry_run`.
2. Använd MCC-policyn ovan, eller lägg till `GOOGLE_ADS_MCP_WRITE_ACCOUNTS` som en JSON-sträng. Exemplet nedan
   använder ett fiktivt kundnummer. Ersätt med ditt kundnummer utan bindestreck,
   kontots valuta och din godkända budgetgräns. En krona är 1 000 000 micros:

   ```json
   {"1234567890":{"currency":"SEK","max_daily_budget_micros":1000000000,"allow_activation":false}}
   ```

   Budgetgränsen gäller per kampanjs genomsnittliga dagsbudget. Den är inte en
   kontogräns och inte ett hårt tak för faktisk dagskostnad. Ingen valutaomräkning
   görs. Fel valuta eller okänt konto blockeras.
3. Publicera och återanslut Claude så att verktygslistan uppdateras. Kontrollera
   `writes_policy_status`, följt av en förhandsgranskning. Den ska svara
   `validated_only`; verifiera i Google Ads att inget ändrats.
4. Skapa en Firestore-databas i **Native mode** i ditt eget projekt, lämpligen i
   samma EU-region som Cloud Run. Serverns runtime-servicekonto behöver
   `roles/datastore.user` för vald databas. Använd minsta tillåtna IAM-scope.
5. Sätt `GOOGLE_ADS_MCP_WRITE_FIRESTORE_PROJECT` till ditt projekt-ID och
   `GOOGLE_ADS_MCP_WRITE_FIRESTORE_DATABASE` till databas-ID:t, exempelvis
   `(default)`. Ingen minnes- eller filbaserad reserv används för skrivning.
6. Spara en slumpmässig signeringshemlighet på minst 32 tecken i Secret Manager
   och referera till den från Cloud Run som `GOOGLE_ADS_MCP_APPROVAL_SECRET`.
   Runtime-servicekontot behöver `roles/secretmanager.secretAccessor` på hemligheten.
   Användaren loggar in på godkännandesidan med samma Google-konto som i vAds.
7. Aktivera Firestore TTL på fältet `delete_after` för collection group
   `ads_mcp_write_plans`. Normala förslag/resultat markeras för radering efter
   30 dagar. TTL-radering är asynkron. Poster som kan ha skickat en ändring med
   okänt resultat behålls tills ägaren stämt av dem. Lås har ingen automatisk TTL.
8. Sätt `GOOGLE_ADS_MCP_WRITE_MODE=approval_required` och publicera. Kör första
   genomförandet på en separat testkampanj efter granskning av exakt förslag.
   Kontots Google Ads-användare måste också ha rätt att göra ändringen.
9. För aktivering måste kontopolicyn uttryckligen ha `allow_activation:true`.
   Aktivering får alltid ett nytt förslag och nytt godkännande. Ett godkännande
   för skapande kan aldrig återanvändas för aktivering.

Använd samma Firestore-projekt och databas i alla revisioner/instanser. Vid byte
av databas: stäng först av skrivning, stäm av oklara körningar och gamla revisioner,
och skapa nya förslag. Återanvänd inte godkännanden från en tidigare driftsättning.
Google Ads klientbibliotek och Firestore använder olika identiteter: Ads använder
den inloggade OAuth-användaren; lagringen använder Cloud Run-servicekontot.

OAuth-state bör också lagras beständigt vid flera instanser eller nya revisioner.
Se huvud-README:ns `GOOGLE_ADS_MCP_STORAGE_*`, JWT-signering och kryptering. Den
lagringen är separat från ändringsförslagen och innehåller OAuth-hemligheter.

## Godkännande och datagränser

Både förhandsvisning och godkännande kräver en giltig webbläsarsession för den
Google-användare som skapade förslaget. Sidan använder samma ursprung för
formulär, HMAC-bundet CSRF-skydd och `Cache-Control: no-store`. Användaren
granskar det aktuella förslaget och skriver Godkänn. Ägarskapet kontrolleras
också i transaktionen som sparar godkännandet. Kontopolicy och plattformens
behörigheter kontrolleras vid genomförandet.


Firestore lagrar minsta nödvändiga före/efter-data, kampanjnamn och ID, tidpunkter,
status och verifierat resultat. Det är annonsdata: begränsa läsning till servern
och ägaren. OAuth-token och godkännandelösenord lagras aldrig i förslaget. Google
Cloud sköter kryptering under transport och standardkryptering i vila. Aktivera
TTL och välj loggretention i ditt eget projekt. Ingen telemetritjänst läggs till.

## Fel, återställning och begränsningar

- Förändrade status-, budget-, valuta- eller delningsuppgifter gör förslaget ogiltigt.
  Förhandsgranska på nytt. Kontrollen är inte en transaktion med Google Ads UI;
  undvik samtidiga manuella ändringar under genomförandet.
- Aktivering kräver att ägaren granskar befintliga annonser, bud och inriktning i
  Google Ads. Förhandsgranskningen är ingen komplett annons- eller policyaudit.
- Vid timeout, avbrott eller misslyckad återläsning efter ett skrivförsök blir
  resultatet `unknown` (eller kvar i `executing` vid processkrasch). Kontot förblir
  låst i Firestore och får inte skrivas igen automatiskt.
- Ägaren stämmer av plan-ID:t mot Google Ads och dess ändringshistorik. Dokumentera
  resultatet i planposten, avsluta som `verified` eller `reconciled_no_write`, sätt
  åter `delete_after` enligt retentionen, och ta först därefter bort motsvarande
  dokument i `ads_mcp_write_locks`. Detta är en manuell driftåtgärd i Google Cloud,
  inte ett MCP-verktyg. Vid osäkerhet: behåll låset.
- En verifierad plan skickas aldrig igen. En ny plan kräver ett nytt godkännande.
- Återställ en budget med ett nytt godkänt förslag. Återställ en aktivering genom
  en godkänd pausning. Skapade kampanjer lämnas pausade; borttagning stöds inte.
- Nödstopp: sätt `GOOGLE_ADS_MCP_WRITE_MODE=dry_run` och skicka all trafik till
  den revisionen. Redan skickade Google-anrop kan inte återkallas med denna flagga.
- Avinstallation: stäng av skrivning, stäm av lås, ta bort `writes`-namnrymden och
  hemlighetsreferensen. Radera journaldata först efter vald retention.

## Konverteringsåtgärder i Google Ads

Tre verktyg använder samma förhandsgranskning, separata webbläsargodkännande,
kontolås och återläsning som kampanjändringarna:

- `preview_create_conversion`: skapa en egen webbplatskonvertering (`WEBPAGE`).
  Ange namn, kategori och räknesätt. Den skapas först efter godkännande.
- `preview_update_conversion`: ändra uttryckligen angivna fält: namn, kategori,
  räknesätt, klick-/visningsfönster och standardvärde med kontots valuta.
- `preview_conversion_primary`: separat förslag för primär/sekundär status.

Ange kundkontot som `customer_id` och det tillåtna förvaltarkontot som
`login_customer_id`. Kontots tillhörighet och valuta kontrolleras vid körning.
Gemensamma konverteringar ägda av ett MCC, GA4-importer, borttagning och ändring
av konverteringstyp/status stöds inte. Befintliga åtgärder måste vara aktiverade
och ägda av det valda kundkontot.

Nya konverteringar blir **aktiverade men sekundära**. Google Ads har inget
pausat läge för konverteringsåtgärder. Sekundära åtgärder kan ändå användas för
budgivning via anpassade mål. Ändringar av befintliga åtgärder kan påverka
rapportering och budgivning direkt. Granska därför före/efter och målens
användning i godkännandesidan. Kampanjlistan visar hela kontots möjliga påverkan,
inte en verifierad lista över kampanjer som använder just åtgärden.

Förhandsgranskningen använder `validate_only`; `execute_approved_plan` skriver
först efter ett separat mänskligt godkännande. Inställningarna läses sedan
tillbaka. Taggar installeras inte och faktisk konverteringsmätning måste
verifieras separat. Inga riktiga konverteringsåtgärder skapas av testsviten.

Exempel till assistenten: ”Förhandsgranska en webbplatskonvertering för
kontaktformulär i kundkonto [riktigt kundnummer], via MCC 597-442-8531.
Namn: Kontaktformulär. Kategori: SUBMIT_LEAD_FORM. Räknesätt: ONE_PER_CLICK.
Visa förslaget för godkännande.”

Källor: [Google Ads konverteringsåtgärder](https://developers.google.com/google-ads/api/docs/conversions/getting-started)
och [primära, sekundära och anpassade mål](https://developers.google.com/google-ads/api/docs/conversions/goals/overview).

## Verifiering

Lokala tester använder bara syntetiska data och mockade Google Ads-anrop. De
bevisar inte att ett visst riktigt konto har behörighet eller att en viss
kampanjtyp kan ändras. Cloud Run, Firestore IAM, webbläsarinloggning och ett
uttryckligen godkänt test måste verifieras efter driftsättning.

```text
python -m unittest discover --buffer -s tests -p '*_test.py'
python -m unittest tests.smoke.smoke_test
```

Källor: [Google Ads mutates](https://developers.google.com/google-ads/api/docs/mutating/overview),
[validate_only](https://developers.google.com/google-ads/api/docs/best-practices/testing),
[pausad kampanjskapning](https://developers.google.com/google-ads/api/samples/add-campaigns),
[Firestore-transaktioner](https://docs.cloud.google.com/firestore/native/docs/manage-data/transactions).


## Manuella sökbud

`writes_preview_cpc_bid` förhandsgranskar ett max-CPC-bud i en sökkampanj
med manuell CPC. Ange kund-, kampanj- och annonsgrupps-ID. För ett enskilt
sökord anger du även kriterie-ID. Ett belopp i kontots valuta anges i mikros,
exempelvis 12 000 000 för 12 SEK på ett SEK-konto. Sidan visar det tidigare
budet, även när det ärvs från annonsgruppen. En ändring av gruppbudet gäller
sökord som ärver det. Varje förslag granskas av sin användare och genomförs med
`writes_execute_approved_plan`. Om utfallet är oklart kan `writes_reconcile_cpc_bid`
läsa tillbaka budet och stämma av låset.

## Användaraktivitet

Sidan `/admin/aktivitet` använder vAds Google-inloggning. Behöriga adresser
finns i `ads_mcp/activity.py`. Firestore samlar ett atomiskt räknevärde per
användare och svensk kalenderdag i `viks_activity_days`. Uppgifter om verktyg,
argument, annonskonton och resultat ingår inte. Registrering sker för
autentiserade MCP-verktygsanrop, även om verktyget sedan returnerar ett fel.
Vid lagringsfel fortsätter verktyget och anrop kan saknas i statistiken.
Vyn visar 30 dagar. För automatisk fysisk radering, aktivera Firestore TTL för
fältet `delete_after` i samlingsgruppen `viks_activity_days`.

## Adminöversikten

- **Felsökning** visar de senaste 150 rapporterade stoppen från sju dagar,
  grupperade på verktyg och felkategori. Vid ett stopp kan verktygssvaret
  bära ett support-ID. Sök också på ett fullständigt förslags-ID för status
  och senast sparat steg. Supportposten sparar avvikande fältnamn utan
  annonsvärden, chattinnehåll eller autentiseringsuppgifter.
- **Verktyg och utrullning** visar aktiv Viks-version, Cloud Run-revision
  och vilka namn servern har monterat. Första observationsdatum börjar
  registreras från den här versionen. För varje verktyg kan en administratör
  välja alla aktiva medlemmar, pilot eller paus. Både verktygslistan och
  anrop kontrolleras. Inställningar kan vara cachade i fem sekunder.
  Anslutningstest och verktygskatalog ingår i alla lägen. Ändringen gäller
  MCP-verktyget, medan befintliga godkännanden och plattformsroller hanteras separat.
- **Anslutningar och behörigheter** visar sparade anslutningar och de resultat som
  medlemmen senast fick via `status_check_connections`. Administratörer kan ge en
  aktiv medlem tillgång till pilotverktyg utan att ändra behörigheter hos
  Google, LinkedIn eller Meta.
- **Ändringshistorik** visar vem som ändrade en pilotroll eller ett verktygs
  åtkomst. Supportposter och anslutningstest får `delete_after` efter 30 dagar,
  och åtkomsthistoriken efter 90 dagar. Firestore kan radera markerade poster
  automatiskt med TTL på `viks_admin_runs`, `viks_admin_connection_checks`
  och `viks_admin_audit`.
