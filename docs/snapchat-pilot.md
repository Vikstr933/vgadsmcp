# Snapchat Ads i Viks

Viks använder [Snap Marketing API](https://developers.snap.com/marketing-api/Ads-API/authentication) direkt. OAuth-behörigheten snapchat-marketing-api omfattar både läsning och skrivning. Viks läser konton, kampanjer, annonsgrupper, annonser, kreativ och aggregerad statistik. Förslag godkänns i webbläsaren av samma Viks-medlem inom 30 minuter. snapchat_execute_plan genomför godkända annonsändringar. Uppladdningskortet har ett eget godkännandesteg för valda filer.

## Konfiguration

1. Välj Viks egen organisation i Snap Business Manager. En organisationsadministratör skapar en OAuth-app under Business Details. Registrera exakt `https://app.viksannonsverktyg.se/snapchat/callback` för produktion.
2. Ange `SNAPCHAT_MCP_CLIENT_ID` i Cloud Run. Bind `SNAPCHAT_MCP_CLIENT_SECRET` till en separat version i Secret Manager. Ge driftkontot läsbehörighet endast på den hemligheten. Lägg inga inloggningsuppgifter i chattar eller källkod.
3. Kontrollera Viks befintliga krypteringsnyckel, Firestore, åtkomst till loggar och hanteringen av OAuth-koder i inkommande URL:er. Aktivera och verifiera TTL för `viks_snapchat_grants.delete_after`. Viks slutar använda kopplingen efter högst 90 dagar även om fysisk radering sker senare.
4. Publicera en granskningsversion med egen registrerad callback vid separat testdomän. Kontrollera `status_tool_catalog` och arbetsflödena `snapchat_reporting` och `snapchat_changes`.
5. Kontrollera TTL för `viks_snapchat_plans.delete_after`. Kontolås i `viks_snapchat_locks` ska ligga kvar vid osäkra resultat. `SNAPCHAT_MCP_WRITE_MODE=dry_run` stänger av skrivflödet. Standardläget är `approval_required` och använder samma Firestore och godkännandehemlighet som Meta.

## Test i Claude

Med `snapchat_insights` kan du välja en enskild kampanj, annonsgrupp eller annons för 1–28 avslutade dagar. Jämför visningar, svep, kostnad, tillägg i varukorg, påbörjade kassor, köp och köpvärde mot Ads Manager med samma attribueringsfönster. Kostnad per köp och ROAS beräknas bara när båda värdena finns och nämnaren är positiv. Belopp visas i kontots valuta. Saknade värden visas som `null`.

- Anslut via Min översikt med ett konto med begränsad rapportåtkomst. Jämför `snapchat_list_accounts` mot den inloggade användarens tillgängliga annonskonton. Kontrollera att en annan användare utan behörighet inte kommer åt kontot.
- Testa `status_check_connections` med product snapchat och snapchat_account_id. Jämför `snapchat_list_campaigns` med Ads Manager. Aktiverad status är inget bevis för leverans.
- Kör `snapchat_compare_delivery` först för kontot och sedan med campaign_id för en kampanj. Använd sju avslutade dagar och jämför med föregående sju i kontots tidszon. Kontrollera visningar, svep och kostnad i kontots valuta. Snap anger att [siffrorna kan vara preliminära i 48 timmar](https://developers.snap.com/marketing-api/Ads-API/measurement). Saknade uppgifter ska aldrig bli noll.
- Testa att växla mätvärde på kortet i Claude. Kontrollera även svaret i en klient utan stöd för interaktiva kort. Bekräfta tokenförnyelse efter utgångstid. Koppla bort och kontrollera att läsning upphör. Återkalla även behörigheten hos Snap när testet är klart.

## Ändringar

- Välj konto och kontrollera underlaget via `snapchat_list_campaigns` och `snapchat_list_objects`.
- `snapchat_preview_change` pausar aktiva kampanjer, annonsgrupper eller annonser, eller ändrar befintlig dagsbudget för kampanj eller annonsgrupp. Ange belopp i kontots valuta.
- `snapchat_preview_create_campaign` förbereder en pausad auktion för kännedom och engagemang eller webbtrafik (`objective=TRAFFIC`). Använd enbart för oreglerat innehåll.
- `snapchat_preview_create_ad_squad` föreslår en pausad annonsgrupp i en verifierad trafikkampanj utan kampanjbudget. Ange ett land, minimiålder (18–50), dagsbudget i kontots valuta och ett framtida tidsintervall med tidszon inom kampanjens period. Gruppen använder automatiska placeringar och bud, optimering för svep och debitering per visning.
- `snapchat_preview_create_ad` använder en befintlig SNAP_ADS-grupp och ett kreativ från samma konto. Välj WEB_VIEW för webbtrafik (annonsformat REMOTE_WEBPAGE) eller SNAP_AD för kännedom. Varje nivå kräver separat godkännande och verifiering. Inget aktiveras.
- Kontrollera förslaget i Viks. Kör `snapchat_execute_plan` efter godkännande. Läs status via `snapchat_plan_status`. Vid osäkerhet används `snapchat_reconcile_plan` för kontroll utan ny skrivning. Om Snap aldrig returnerade ett nytt objekt-ID krävs manuell kontroll av kontot och låset.


## Från uppladdning till aktivering i Claude

1. Bekräfta vilket annonskonto som ska ta emot filerna. Be Claude öppna
   `snapchat_prepare_upload`. Välj eller dra in filer och skriv **Godkänn**
   i kortet. Viks ger också en länk för klienter som saknar uppladdningskort.
   Välj en MP4- eller MOV-video på upp till 256 MiB. Viks skickar större
   videor i delar och visar hur långt uppladdningen har kommit. För flera
   filer gäller högst tio filer och 28 MiB sammanlagt, med högst 5 MiB
   per JPG- eller PNG-bild och 25 MiB per video.
2. Läs `snapchat_upload_status`. Snapchat kan behöva tid att bearbeta
   materialet. Använd ett media-ID först när `ready` är sant. Kontrollera
   status innan du startar en ny uppladdning om utfallet är oklart.
3. För en webbannons, skapa ett godkänt WEB_VIEW-kreativ med
   `snapchat_preview_create_web_creative`. Ange Snap-profilens ID, rubrik,
   HTTPS-länk och knapp. Profil-ID kan visas på befintliga kreativa.
   För ett konto utan befintligt kreativ väljer du en publik profil i Snap
   och anger dess ID. Skapa annonsen pausad med det verifierade kreativ-ID:t.
4. Använd `snapchat_preview_activation` när annonsen ska kunna leverera.
   Välj kampanj, annonsgrupp eller annons. Granska budget, status och vilka annonser som påverkas innan du godkänner i Viks. Kontrollera konfigurerad status och faktisk leverans var för sig.

[Snap Marketing API – media](https://developers.snap.com/marketing-api/Ads-API/media)
· [Snap Marketing API – annonser](https://developers.snap.com/marketing-api/Ads-API/ads)
