# Bilduppladdning till Meta Ads

Anslut ditt eget Meta-konto under **Min översikt → Meta Ads → Anslut Meta** i Viks.
Använd samma Viks-konto i webbläsaren och i Claude. Claude använder
`meta_images_list_accounts` för att hitta rätt annonskonto och kör sedan
`meta_images_prepare_upload` med kontots numeriska ID.
Välj eller dra upp till tio JPG- eller PNG-bilder till kortet i Claude. Du kan
lägga till fler filer, granska miniatyrerna och byta ut eller ta bort enskilda
bilder. Granska annonskontot och skriv **Godkänn** för att skicka. Om du ändrar
urvalet behöver du skriva **Godkänn** igen. Klienter som saknar stöd för kort
kan öppna den personliga länken i webbläsaren. Högsta filstorlek är 5 MiB och
16 megapixel per fil samt 20 MiB totalt.

Kortet ber Claude läsa `meta_images_upload_status` med förslags-ID:t. Verktyget returnerar
bildens filnamn, mått och `image_hash` när Meta har bekräftat uppladdningen. Vid
delvis lyckad uppladdning kan de bekräftade bilderna användas direkt. Kontrollera
bildbiblioteket om utfallet för någon bild är oklart före ett nytt försök. Samma
godkännande kan användas en gång. Verktygen skapar inga annonser.

## Överför privat Drive-material direkt

1. Anslut även Drive och länka kundens mapp i Viks. Lista filerna med
   `drive_list_material` och välj det exakta Meta-annonskontot med
   `meta_images_list_accounts`.
2. Kör `meta_images_preview_drive_upload` med mappsökvägen och valda fil-ID:n.
   Granska filnamn, versioner och annonskonto på länken i Viks. Godkännandet
   startar överföringen. Filernas delningsinställningar behöver inte ändras.
3. Läs `meta_images_drive_upload_status` i Claude. Använd bekräftade
   `image_hash` från målkontot. För MP4 kan en accepterad uppladdning
   bearbetas hos Meta. Vänta tills videoresultatet visar `processing: ready`.
4. Förhandsgranska en pausad videoannons med `meta_ads_preview_create_ad`.
   Ange `video_id`, överföringens `upload_plan_id` och en verifierad
   `thumbnail_image_hash` från samma annonskonto under `website_creative.video`.
   Videoannonsen har ett eget godkännande.

Stödet omfattar upp till tio JPG/PNG per förslag, högst 5 MiB per fil och
20 MiB totalt, eller en video (MP4 eller MOV) på högst 256 MiB i ett eget
förslag. Videon mellanlagras i minnet hos Cloud Run före överföringen, så
tjänsten behöver minst 1 GiB minne och en tidsgräns för anrop på minst
15 minuter. Viks kontrollerar
att Drive-version, innehåll och målkonto matchar godkännandet. Kontrollera
resultatet i Meta vid ett osäkert utfall innan ett nytt förslag skapas.

## Facebook Login for Business

1. Äg utvecklarappen i Viks business portfolio. Välj användningsfallet för
   Marketing API och öppna **Facebook Login for Business** i appen.
2. Skapa en konfiguration av typen **User access token** med behörigheten
   `ads_management`. Lägg till `https://app.viksannonsverktyg.se/meta/callback`
   under **Valid OAuth Redirect URIs** för produktion.
3. Ange `META_MCP_APP_ID` och `META_MCP_LOGIN_CONFIG_ID` i Cloud Run. Anslut
   `META_MCP_APP_SECRET` till apphemlighetens version från Secret Manager.
   Ange `https://app.viksannonsverktyg.se/privacy.html` som integritetspolicy.
   Fältet för instruktioner för dataradering kan peka på
   `https://app.viksannonsverktyg.se/privacy.html#radering-meta`.
4. För intern testning i Development-läge använder testaren en approll och ett
   Meta-konto med annonsbehörighet på testkontot. För ordinarie åtkomst till
   externa kundkonton kräver Meta App Review och Advanced Access för
   `ads_management`. Approllen ersätter aldrig åtkomsten till annonskontot.

Viks sparar behörigheten krypterad per Google-identitet. En ny Meta-anslutning
gör äldre bilduppladdningsförslag för den personliga anslutningen ogiltiga.
Välj **Koppla bort** i Viks för att ta bort den sparade behörigheten.
Aktivera TTL på `viks_meta_grants.delete_after` för utgångna behörigheter.

## Serverinställningar för befintligt pilotkonto

- `META_IMAGE_UPLOAD_OWNER_EMAIL` är den verifierade Viks-användarens Google-adress.
- `META_IMAGE_UPLOAD_ACCOUNT_ID` är det enda annonskonto som anslutningen får använda.
- `META_IMAGE_UPLOAD_ACCESS_TOKEN` sätts via Secret Manager. Använd ett godkänt
  Meta Marketing API-token med `ads_management` och åtkomst till just detta konto.
  Be aldrig användaren klistra in en token i Claude.
- Pilotanslutningen kan användas av den aktiverade Viks-användaren medan den
  personliga anslutningen konfigureras. En personlig anslutning används för nya
  förslag när den finns.
- Den befintliga HTTPS- och Firestore-konfigurationen för Viks godkännanden krävs.
  Aktivera Firestore TTL på `viks_meta_image_plans.delete_after` för avslutade och
  utgångna förslag. Poster med oklart utfall behålls för uppföljning.
- Anslut Claude till `GOOGLE_ADS_MCP_BASE_URL` följt av `/mcp`.
  Uppladdningskortet har en tillfällig biljett knuten till användaren och förslaget.
  Bara det registrerade Claude-kortets webborigin kan använda den här vägen i webbläsaren.

Formuläret tar emot uttryckligen valda filer från användaren. Det använder ingen
Drive-API-behörighet. Kortet skickar filerna till Viks utan att lägga originalen i
Claude-meddelanden eller MCP-verktygsanrop. Se [Metas API för
kontots bildbibliotek](https://developers.facebook.com/docs/marketing-api/reference/ad-account/adimages/).
