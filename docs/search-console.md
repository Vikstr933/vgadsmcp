# Google Search Console i Viks

Search Console kompletterar Google Ads och GA4 med resultat från Googles organiska sökning.
Använd sökfrågor och landningssidor som underlag för innehåll och sökordsidéer.
Håll organiska klick, betalda klick och GA4-sessioner isär i rapporter.

## Anslutning

1. Aktivera [Search Console API](https://console.cloud.google.com/apis/library/searchconsole.googleapis.com)
   i det Google Cloud-projekt som äger Viks OAuth-klient.
2. Lägg till `https://www.googleapis.com/auth/webmasters.readonly` under **Google Auth Platform → Data Access**.
   Granska verifieringskrav i projektet för den nya behörigheten.
3. Öppna [Min översikt](https://app.viksannonsverktyg.se/mitt-konto), välj **Anslut Google Search Console**
   och godkänn med det Google-konto som redan har åtkomst till rätt egendom.
4. I Claude kan du be Viks köra `status_check_connections` med `product="gsc"` och sedan
   `gsc_list_properties`. Välj egendomen med exakt ID från listan.

## Verktyg

- `gsc_list_properties` listar egendomar och användarens behörigheter.
- `gsc_search_analytics` läser klick, visningar, CTR och position per sökfråga, sida,
  land, enhet, datum eller sökutseende. Använd filter för ett visst urval.
- `gsc_compare_periods` jämför Googles färdigbehandlade totalsiffror för två perioder.
- `gsc_inspect_url` läser Googles indexerade version och status för en URL.
- `gsc_list_sitemaps` visar inskickade webbplatskartor, varningar och fel.

Detaljrader kan utelämna anonymiserade sökningar eller begränsas av Google. Hämta totalsiffror
utan dimensioner. Datum i Search Console följer Pacific Time. URL-inspektionen återger den
indexerade versionen och ersätter inte ett livetest.

[AminForou/mcp-gsc](https://github.com/AminForou/mcp-gsc) gav inspiration till verktygsurvalet.
Viks använder sin egen per-användare-anslutning direkt mot
[Googles Search Console API](https://developers.google.com/webmaster-tools/v1/api_reference_index).

