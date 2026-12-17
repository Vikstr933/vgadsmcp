# Meta Ads i Viks

Anslut ditt eget Meta-konto under **Min översikt → Meta Ads**. Claude använder
samma Viks-medlemskap som i webbläsaren. Börja med `meta_images_list_accounts`
för att identifiera annonskontot. Rapportering och ändringar använder den
personliga Meta-anslutningen.

`status_tool_catalog` visar den aktuella serverversionen och vilka verktyg
Claude ska kunna hitta. Kör `status_check_connections` med exakt annonskonto
för att kontrollera läsåtkomst och vilken annonsroll Meta visar. En rollkontroll
är inte ett skrivtest.

Om Meta inte visar en annonsroll i rollfältet kontrollerar Viks att den
personliga anslutningen har `ads_management` och att Meta tillåter en
kontospecifik läsning som kräver `ADVERTISE` eller `MANAGE`. Det kan ge stöd
för partneråtkomst även när rollfältet är ofullständigt. Den faktiska åtgärden
kräver ditt godkännande i Viks och Meta bedömer alltid själva skrivningen.

## Rapportering

- `meta_ads_list_campaigns`, `meta_ads_list_ad_sets` och `meta_ads_list_ads`
  visar namn, ID, konfigurerad status och leveransstatus. Budgetar visas på
  kampanj- och annonsuppsättningsnivå där Meta returnerar dem.
- `meta_ads_insights` rapporterar på konto-, kampanj-, annonsuppsättnings-
  och annonsnivå för angivna start- och slutdatum. Resultaten inkluderar utgifter,
  visningar, räckvidd, klick, händelsetyper, konverteringsvärden och köp-ROAS
  när Meta returnerar dessa uppgifter. Rapporten använder annonsuppsättningens
  attribution och rapporterar åtgärder vid visningstidpunkten.
- Följ `next_cursor` med samma val för att läsa nästa sida. Om Meta nekar en
  Insights-rapport på grund av behörighet, kontrollera `ads_read` i ViksMCP:s
  Facebook Login for Business-konfiguration och anslut sedan på nytt.
- `meta_ads_diagnose_delivery` läser status och kända signaler för objektet
  och dess överordnade annonsenheter. Ange båda datumen för att även se
  rapporterade visningar. `meta_ads_search_interests` hittar intresse-ID:n.
  `meta_ads_estimate_reach` läser ett estimat där Meta stödjer annonsuppsättningen.

## Produktkataloger och flöden

- Använd `meta_ads_inspect_ad_set_catalog` för att se vilka katalog- och produktuppsättnings-ID:n
  Meta lämnar för annonsuppsättningen och dess kampanj.
- Använd `meta_ads_list_catalog_businesses` för att hitta rätt företagsportfölj.
  `meta_ads_list_product_catalogs` kan också utgå från annonskontots ägande portfölj.
  Välj `shared` i byråns portfölj för kataloger som kunder delat med byrån.
- `meta_ads_list_catalog_resources` visar produktflöden, produktuppsättningar eller produktstatus.
  Kör `meta_ads_list_catalog_feed_uploads` för importhistorik och
  `meta_ads_list_catalog_upload_errors` för feltyp, allvarlighetsgrad och antal.
  Verktygen läser sammanfattningar. Flödesadresser, inloggningsuppgifter och råa felrader ingår inte.

För behörighetsfel, kontrollera katalogrollen samt `business_management` och
`catalog_management` i ViksMCP:s Meta-app och inloggningskonfiguration. När en
behörighet lagts till ansluter medlemmen på nytt i Min översikt.

När du börjar från en annons kan `meta_ads_trace_catalog_ad` läsa produktuppsättningen på själva
annonsmaterialet. Om katalogens flödeslista avvisas försöker Viks identifiera flöden från
ett urval av produkter i uppsättningen. Ett urval täcker bara de produkter som lästes.
Använd `meta_ads_list_catalog_error_samples` för SKU och radnummer i Metas felprover. `meta_ads_find_catalog_product`
kopplar ett exakt SKU till Metas produkt-ID när artikeln finns i katalogen.

`meta_ads_preview_edit_catalog_product` kan rätta titel, beskrivning eller varumärke när produkten hanteras direkt
i Meta och ägaren bekräftar källan vid godkännandet. Produkter i kataloger med externa
flöden rättas i källsystemet.

`meta_ads_preview_create_catalog_ad` skapar en ny pausad annons som använder godkänt
katalogmaterial i källannonsens annonsuppsättning. Viks kontrollerar att den valda
produktuppsättningen hör till katalogen och att kopplingen är densamma vid genomförandet.

Använd `meta_ads_diagnose_catalog_feed` för att skilja en sen eller oavslutad import från varningar i en
tidigare lyckad import. Rapporten anger om jämförelseintervallet kommer från
schemat eller från tidigare importer. Orsaken behöver kontrolleras i källsystemet.

## Ändringar

- `meta_ads_preview_budget` visar föreslaget belopp för en befintlig dags- eller
  livstidsbudget på rätt kampanj eller annonsuppsättning.
- `meta_ads_preview_pause` visar en föreslagen paus av en kampanj,
  annonsuppsättning eller annons.
- `meta_ads_preview_activation` är ett separat förslag som visar berörda
  annonser och budget innan du godkänner att leverans får starta.
  Efter genomförandet betyder en verifierad konfigurerad status **Aktiv**
  att Meta lagrat ändringen. Leverans bedöms separat.
- Granska konto, objekt och före- och eftervärde på godkännandesidan i Viks.
  Skriv **Godkänn** och gå sedan tillbaka till Claude för att genomföra
  förslaget med `meta_ads_execute_approved_plan`. Förslaget gäller i 30 minuter.
- Viks kontrollerar att Meta-anslutningen, valutan, annonsbehörigheten och
  granskat objekttillstånd fortfarande stämmer. **Verifierad** kräver att Meta
  visar det godkända värdet vid återläsning. Använd `meta_ads_plan_status` för
  sparad status och `meta_ads_reconcile_plan` för att kontrollera en osäker
  körning. Avstämningen hämtar det befintliga objektet i Meta och visar
  avvikande fält, godkänt värde och Metas värde i `verification_differences`.
  Numreringen av till exempel karusellkort börjar på 1. Om Meta ännu inte har
  läst tillbaka hela ändringen kan Claude stämma av igen via samma verktyg.
  Kontospärren släpps när värdena matchar. Andra förslag kräver sina egna
  godkännanden.
  När Meta lägger till datum och tekniskt ID efter det godkända interna
  kreativnamnet vid annonsskapande matchar Viks namnet utan det suffixet.
  Annonsens namn och kreativets innehåll jämförs fortfarande.

## Godkänn flera pausade Meta-annonser

Claude förhandsvisar först varje annons. Därefter samlar
`meta_ads_preview_ad_approval_batch` två till 25 väntande förslag från samma
annonskonto och kampanj på en sida i Viks. Förslagen visas per
annonsuppsättning. Du kan granska bilder och annonsinställningar, godkänna
valda annonser eller godkänna alla väntande på sidan. Samma länk kan användas
för resten så länge deras ursprungliga förslag gäller.

Efter godkännandet använder Claude `meta_ads_execute_ad_approval_batch`.
Verktyget skapar och verifierar godkända annonser i turordning och visar
status för varje annons. En osäker skrivning kräver avstämning före fortsatt
körning. Alla nya annonser skapas pausade. Aktivering kräver ett eget
godkännande.

## Kontrollera webbplatspixel på flera annonser

Använd `meta_ads_check_website_pixels` med annonskontots ID, upp till tio
exakta annons-ID:n och `expected_pixel_id`. Verktyget läser
`ad.tracking_specs` och returnerar de webbplatspixlar Meta uttryckligen listar
för varje annons. Hämta annons-ID:n med `meta_ads_list_ads` vid behov.

- `match` betyder att pixeln finns i svaret. Eventuella ytterligare pixlar
  framgår av listan.
- `different_pixel` och `not_listed` beskriver pixel-ID:n i de
  annonsinställningar Meta returnerade.
- `unavailable` betyder att Viks saknar ett tillräckligt svar från Meta.

Kontrollen gäller konfigurationen på annonsen. Händelser på webbplatsen,
konverteringsmätning och annonsuppsättningens optimering kontrolleras separat.

Om pixeln behöver läggas till på en befintlig annons använder Claude
`meta_ads_preview_add_website_pixel` med exakt annonskonto-ID, annons-ID
och pixel-ID. Viks behåller tidigare spårningsregler och ber Meta
förhandsvalidera ändringen på samma annons. Det krävs ett godkännande för
varje annons. Viks skriver enbart spårningsinställningen och läser sedan
tillbaka pixeln, övriga spårningsregler och annonsens konfigurerade status.
Meta kan avvisa uppdatering beroende på hur annonsen skapades.

Ange `website_pixel_id` när en ny pausad webbplatsannons ska ha en explicit
pixel. Viks förhandsvaliderar då annonsen med pixeln och verifierar den vid
återläsning efter skapandet.

## Skapa pausade annonser och redigera befintliga

- Använd `meta_ads_preview_create_campaign`, sedan
  `meta_ads_preview_create_ad_set` och `meta_ads_preview_create_ad` med ID:t
  som Meta bekräftat i föregående steg. Granska och godkänn varje förslag i Viks
  före körning. Kampanjen, annonsuppsättningen och annonsen skapas pausade.
- Kampanjmålen för skapande är trafik, försäljning, webbplatsleads och
  räckvidd eller visningar. Bestäm om budgeten ska ligga på kampanjen eller
  annonsuppsättningen. En livstidsbudget på annonsuppsättningen kräver sluttid.
  För webbkonverteringar anges pixel och händelse. Ange betalare och
  förmånstagare när Metas regler för målmarknaden kräver uppgifterna.
- Hämta sidor, bilder, pixlar, målgrupper och kreativmaterial med
  `meta_ads_list_assets`. Skapa en webbplatsannons med en bild eller
  karusellbilder från kontots bildbibliotek. Det går också att välja ett
  befintligt kreativ-ID från samma annonskonto. Godkännandesidan visar
  bildförhandsvisningar när Meta tillhandahåller bildens URL.
- För en enkelannons med olika bilder använder du `image_hash` för den
  kvadratiska bilden och `portrait_image_hash` för en separat 9:16-bild från
  samma annonskonto. Den kvadratiska bilden är standard. Den stående visas
  i Reels och Stories på Instagram och Facebook enligt placeringsreglerna.
- Läs annonsuppsättningen med `meta_ads_get_ad_set_targeting` innan du kör
  `meta_ads_preview_edit_ad_set_targeting`. Förslaget kan ändra länder,
  åldrar, kön, egna målgrupper, intressen och automatiska eller manuella
  placeringar. Andra målgruppsinställningar följer med från originalet.
- Läs kreativmaterialet med `meta_ads_get_ad_creative` innan du kör
  `meta_ads_preview_edit_ad_creative`. Byt text eller bild i vanliga
  länkannonser, på karusellkort eller i befintliga numrerade tillgångsvarianter.
  För videoannonser kan verktyget ändra text och miniatyrbild. Viks kopplar
  det nya materialet till samma annons med aktuell status. Katalogmaterial,
  partnerannonser och vissa avancerade placeringstillgångar behöver ett
  separat flöde. Metas annonsgranskning och befintliga inläggsreaktioner kan
  påverkas av ett materialbyte.
- För manuella bildkaruseller kan ett bildbyte på befintliga kort bevara
  Metas porträttinställningar, skärmbilder av målsidan och stödda inställningar
  för webbplatslänkar. Inställningen för skärmbilder måste återläsas med samma
  innehåll innan Viks kopplar ersättningsmaterialet till annonsen.
  Viks validerar hela ersättningen med Meta före godkännandet och kontrollerar
  kreativmaterialet innan det kopplas till samma annons. Om en inställning
  stoppar kopieringen visar `meta_ads_get_ad_creative` vilka fält som står
  i vägen i `carousel_image_copy_blockers`. Förhandsgranskningen visar dem
  också när Viks inte kan bevara dem i den begärda ändringen.
- Stäm av en osäker skapning med `meta_ads_reconcile_plan` och förslags-ID:t.
  Om Claude saknar förslags-ID:t kan det ange `account_id` och det sparade
  `created_object_id` för att hitta rätt körning. Om Meta aldrig lämnade ett
  objekts-ID kan Claude slå upp objektet i Meta och ange dess ID tillsammans
  med det ursprungliga förslags-ID:t. Avstämningen ändrar bara förslagets
  verifieringsstatus i Viks när resultatet matchar.

Driften använder Viks befintliga godkännandesignering och Firestore.
`META_MCP_WRITE_MODE=dry_run` stänger av förslag och ändringar. Auktorisering
för ändringar använder `ads_management` och den inloggade personens
annonsbehörighet hos Meta. För externa kunder gäller appens åtkomstnivå
och Metas App Review.

`META_MCP_BUDGET_LIMITS` kan ange budgetgränser separat per Meta-annonskonto.
Nyckeln är konto-ID. Värdet innehåller `currency` och valfria heltal för
`max_daily_minor`, `max_lifetime_minor`, `max_increase_percent` och
`max_decrease_percent`. Beloppsgränserna anges i Metas valutaenheter.
För SEK motsvarar exempelvis `100000` 1 000 kr.

## 9:16-bilder i befintliga Instagram Reels-karuseller

1. Kör `meta_ads_inspect_reels_carousel` med annons-ID för att läsa de
   numrerade korten. Verktyget kräver en egen Instagram Reels-regel och en
   separat standardversion av karusellen.
2. Kör `meta_ads_validate_reels_carousel_images` med kortnummer och
   befintliga bildhashar från samma konto. Viks kontrollerar originalformatet
   9:16 och skickar Metas `validate_only`-anrop för kreativmaterialet.
   Kontroll av hur materialet visas eller levereras görs i Ads Manager.
3. Kör `meta_ads_preview_edit_reels_carousel` för att se bytet och godkänna det
   i Viks. Standardversionen, övriga placeringsregler och samma annons-ID
   bevaras vid genomförandet.

## Referenser

Metas [hostade Ads MCP](https://en-gb.facebook.com/business/learn/lessons/ai-for-meta-advertising)
finns på `https://mcp.facebook.com/ads` och kan anslutas separat i Claude.
Viks använder [Marketing API](https://developers.facebook.com/docs/marketing-api/reference/v27.0/)
direkt med sin egen personliga OAuth-anslutning och sitt eget godkännandeflöde.
Se [Ads Insights](https://developers.facebook.com/docs/marketing-api/insights/),
[Meta-kontoroller](https://developers.facebook.com/docs/business-management-apis/business-asset-management/overview/)
och [Metas valutaenheter](https://github.com/facebookincubator/catalogue-of-api-solutions/blob/main/CONVENTIONS.md).
Se även Metas referenser för [kampanjer](https://developers.facebook.com/docs/marketing-api/reference/ad-campaign-group/),
[annonsuppsättningar](https://developers.facebook.com/docs/marketing-api/reference/ad-campaign/),
[annonser](https://developers.facebook.com/docs/marketing-api/reference/adgroup/),
[placeringar](https://developers.facebook.com/docs/marketing-api/audiences/reference/placement-targeting/)
och [kreativmaterial](https://developers.facebook.com/docs/marketing-api/reference/adcreative/).

[GoMarbles publika MCP](https://github.com/gomarble-ai/facebook-ads-mcp-server)
med [MIT-licens](https://github.com/gomarble-ai/facebook-ads-mcp-server/blob/main/LICENSE)
och [ArmaVitas publika MCP](https://github.com/EfrainTorres/armavita-meta-ads-mcp)
jämfördes som referenser för rapportering och kontohantering. Viks använder
sin egen implementation utan externa MCP-beroenden.


## Samlade statusändringar och kopior

- Använd samma samlingslänk för 2–25 annonser i en kampanj. Samla skapande,
  aktivering respektive paus i separata länkar. Godkänn hela urvalet eller
  välj annonser på granskningssidan. Viks visar budget vid aktivering.
- Använd `meta_ads_preview_duplicate` för en pausad kopia av en kampanj,
  annonsuppsättning eller annons i samma konto. Granska alla kopierade värden
  och kontrollera den nya placeringen i kampanjstrukturen. Underliggande
  objekt behöver egna förslag.
- Använd `meta_ads_search_cities` för ortsnycklar och välj önskad radie vid behov.
  Granska Advantage+ och breddning av anpassade målgrupper vid skapande och
  redigering. Kontrollera de sparade värdena efter ändringen.
- När Meta begränsar anropen visar Viks en väntetid. Samlade ändringar stannar
  vid fel. Kontrollera resultaten innan du fortsätter. Ett kontolås kan
  släppas automatiskt om det tidigare förslaget tillhör samma medlem och
  avstämningen kan bekräfta resultatet.
