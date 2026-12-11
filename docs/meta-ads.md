# Meta Ads i Viks

Anslut ditt eget Meta-konto under **Min översikt → Meta Ads**. Claude använder
samma Viks-medlemskap som i webbläsaren. Börja med `meta_images_list_accounts`
för att identifiera annonskontot. Rapportering och ändringar använder den
personliga Meta-anslutningen.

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

## Ändringar

- `meta_ads_preview_budget` visar föreslaget belopp för en befintlig dags- eller
  livstidsbudget på rätt kampanj eller annonsuppsättning.
- `meta_ads_preview_pause` visar en föreslagen paus av en kampanj,
  annonsuppsättning eller annons.
- Granska konto, objekt och före- och eftervärde på godkännandesidan i Viks.
  Skriv **Godkänn** och gå sedan tillbaka till Claude för att genomföra
  förslaget med `meta_ads_execute_approved_plan`. Förslaget gäller i 30 minuter.
- Viks kontrollerar att Meta-anslutningen, valutan, annonsbehörigheten och
  granskat objekttillstånd fortfarande stämmer. **Verifierad** kräver att Meta
  visar det godkända värdet vid återläsning. Använd `meta_ads_plan_status` för
  sparad status och `meta_ads_reconcile_plan` för att kontrollera en osäker
  körning. Återläsning skriver aldrig till Meta. Om värdet fortfarande avviker
  behöver körningen utredas innan nästa ändring på kontot.

Driften använder Viks befintliga godkännandesignering och Firestore.
`META_MCP_WRITE_MODE=dry_run` stänger av förslag och ändringar. Auktorisering
för ändringar använder `ads_management` och den inloggade personens
annonsbehörighet hos Meta. För externa kunder gäller appens åtkomstnivå
och Metas App Review.

## Referenser

Metas [hostade Ads MCP](https://en-gb.facebook.com/business/learn/lessons/ai-for-meta-advertising)
finns på `https://mcp.facebook.com/ads` och kan anslutas separat i Claude.
Viks använder [Marketing API](https://developers.facebook.com/docs/marketing-api/reference/v27.0/)
direkt med sin egen personliga OAuth-anslutning och sitt eget godkännandeflöde.
Se [Ads Insights](https://developers.facebook.com/docs/marketing-api/insights/),
[Meta-kontoroller](https://developers.facebook.com/docs/business-management-apis/business-asset-management/overview/)
och [Metas valutaenheter](https://github.com/facebookincubator/catalogue-of-api-solutions/blob/main/CONVENTIONS.md).

[GoMarbles publika MCP](https://github.com/gomarble-ai/facebook-ads-mcp-server)
med [MIT-licens](https://github.com/gomarble-ai/facebook-ads-mcp-server/blob/main/LICENSE)
och [ArmaVitas publika MCP](https://github.com/EfrainTorres/armavita-meta-ads-mcp)
jämfördes som referenser för rapportering och kontohantering. Viks använder
sin egen implementation utan externa MCP-beroenden.
