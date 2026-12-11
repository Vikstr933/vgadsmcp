# Bilduppladdning till Meta Ads

Claude använder `meta_images_prepare_upload` med Meta-annonskontots numeriska ID.
Välj upp till tio JPG- eller PNG-bilder i kortet i Claude, från datorn eller en
synkad mapp. Granska annonskontot, skriv Godkänn och skicka. Klienter som saknar
stöd för kort kan öppna den personliga länken i webbläsaren. Högsta filstorlek
är 5 MiB per fil, 16 megapixel och 20 MiB totalt.

Kortet ber Claude läsa `meta_images_upload_status` med förslags-ID:t. Verktyget returnerar
bildens filnamn, mått och `image_hash` när Meta har bekräftat uppladdningen. Vid
delvis lyckad uppladdning kan de bekräftade bilderna användas direkt. Kontrollera
bildbiblioteket om utfallet för någon bild är oklart före ett nytt försök. Samma
godkännande kan användas en gång. Verktygen skapar inga annonser.

## Serverinställningar

- `META_IMAGE_UPLOAD_OWNER_EMAIL` är den verifierade Viks-användarens Google-adress.
- `META_IMAGE_UPLOAD_ACCOUNT_ID` är det enda annonskonto som anslutningen får använda.
- `META_IMAGE_UPLOAD_ACCESS_TOKEN` sätts via Secret Manager. Använd ett godkänt
  Meta Marketing API-token med `ads_management` och åtkomst till just detta konto.
  Be aldrig användaren klistra in en token i Claude.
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
