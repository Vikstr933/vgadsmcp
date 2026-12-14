# Felsök köp i Viks

Kör `gtm_diagnose_purchase_tracking` med GTM-kontot och webbcontainern samt datumintervallet. Lägg
till valda kundresurser för GA4, Meta och server-GTM när du känner till deras ID:n.
En Shopify-siffra som du matar in används som referens för samma period.

- **GTM** visar observerbara taggar, triggers, destinations-ID:n och ytterligare samtyckeskrav i den publicerade versionen. För server-GTM visas bland annat klienter och de rapporterade servervärdarna. Matchande värdnamn visar en konfigurerad väg.
- **GA4** visar nyckelhändelsen och det rapporterade antalet `purchase`-händelser. Ange webbströmmens mät-ID för ett svar för den strömmen. Utan mät-ID använder vi den enda synliga webbströmmen vid en fullständig lista eller anger att rapporten omfattar egendomen.
- **Meta** visar vald pixelreferens på en angiven annons och försöker läsa aggregerade köpsignaler för den valda pixeln. Pixelrelationen behöver bekräftas via annonsens spårning eller annonskontots pixellista.

GA4 och Meta kan använda olika tidszoner och datakällor. Använd totalsiffrorna för
felsökning. Verifiera ett enskilt köp i Tag Assistant och Meta Events Manager.
När du har observerat båda kanalerna för samma testköp kan du mata in om
`event_id` finns i båda och om de matchar. Ange aldrig orderuppgifter eller
själva händelse-ID:t i testunderlaget.

Ett GTM-fel kan därefter hanteras genom ett separat ändringsförslag. Testa
arbetsytan innan du godkänner och genomför en publicering.
