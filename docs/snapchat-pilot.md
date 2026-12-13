# Snapchat Ads i Viks

Viks använder [Snap Marketing API](https://developers.snap.com/marketing-api/Ads-API/authentication) direkt. OAuth-behörigheten snapchat-marketing-api omfattar både läsning och skrivning. Piloten tillåter enbart GET för konton, kampanjer och aggregerad statistik. POST används hos inloggningstjänsten för kodutbyte och förnyelse.

## Innan piloten öppnas

1. Välj Viks egen organisation i Snap Business Manager. En organisationsadministratör skapar en OAuth-app under Business Details. Registrera exakt `https://app.viksannonsverktyg.se/snapchat/callback` för produktion.
2. Ange `SNAPCHAT_MCP_CLIENT_ID` i Cloud Run. Bind `SNAPCHAT_MCP_CLIENT_SECRET` till en separat version i Secret Manager. Ge driftkontot läsbehörighet endast på den hemligheten. Lägg inga inloggningsuppgifter i chattar eller källkod.
3. Kontrollera Viks befintliga krypteringsnyckel, Firestore, åtkomst till loggar och hanteringen av OAuth-koder i inkommande URL:er. Aktivera och verifiera TTL för `viks_snapchat_grants.delete_after`. Viks slutar använda kopplingen efter högst 90 dagar även om fysisk radering sker senare.
4. Publicera en granskningsversion med egen registrerad callback vid separat testdomän. Kontrollera `status_tool_catalog` och `snapchat_reporting`.

## Test i Claude

- Anslut via Min översikt med ett konto med begränsad rapportåtkomst. Jämför `snapchat_list_accounts` mot den inloggade användarens tillgängliga annonskonton. Kontrollera att en annan användare utan behörighet inte kommer åt kontot.
- Testa `status_check_connections` med product snapchat och snapchat_account_id. Jämför `snapchat_list_campaigns` med Ads Manager. Aktiverad status är inget bevis för leverans.
- Kör `snapchat_compare_delivery` först för kontot och sedan med campaign_id för en kampanj. Använd sju avslutade dagar och jämför med föregående sju i kontots tidszon. Kontrollera visningar, svep och kostnad i kontots valuta. Snap anger att [siffrorna kan vara preliminära i 48 timmar](https://developers.snap.com/marketing-api/Ads-API/measurement). Saknade uppgifter ska aldrig bli noll.
- Testa att växla mätvärde på kortet i Claude. Kontrollera även svaret i en klient utan stöd för interaktiva kort. Bekräfta tokenförnyelse efter utgångstid. Koppla bort och kontrollera att läsning upphör. Återkalla även behörigheten hos Snap när testet är klart.
