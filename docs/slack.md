# Slack i Viks

En medlem kan ansluta flera separata Slack-arbetsytor i [Slack-arbetsytor](https://app.viksannonsverktyg.se/slack). Varje arbetsyta auktoriseras med medlemmens egen Slack-användare. Viks sparar krypterad åtkomst för varje kombination av medlem och arbetsyta. Viks hämtar meddelanden på begäran och sparar ingen meddelandetext eller sökfråga. Innehåll som skickas till Claude kan finnas kvar i chatten.

## App och driftsättning

1. Skapa en Viks-app i [Slack API](https://api.slack.com/apps) för intern testning i Social Zenses arbetsyta. Slack Real-time Search API är tillgängligt för interna appar och Marketplace-appar. För en Viks-app distribuerad till separata kundorganisationer behöver sökningen Marketplace-godkännande. Slack begär också en upplevelse i Slack för appar med realtidssökning. Verifiera det kravet före ansökan. Börja med en testarbetsyta och ett konto med fullvärdigt medlemskap. [Slack Real-time Search API](https://docs.slack.dev/apis/web-api/real-time-search-api/)
2. Lägg till exakt `https://app.viksannonsverktyg.se/slack/callback` i **OAuth & Permissions → Redirect URLs**. Lägg till behörigheterna nedan under **User Token Scopes**. Viks använder personlig användaråtkomst. Slack-händelseprenumerationer och bot- eller skrivbehörigheter behövs inte. [Slack OAuth](https://docs.slack.dev/authentication/installing-with-oauth/)
3. Sätt `SLACK_MCP_CLIENT_ID` i Cloud Run. Spara appens Client Secret i Secret Manager och koppla den till miljövariabeln `SLACK_MCP_CLIENT_SECRET`. Ge tjänstens körkonto åtkomst till just den hemligheten. Min översikt visar Slack när båda variablerna finns.
4. Aktivera Firestore TTL för `delete_after` på samlingsgruppen `viks_slack_grants` och använd samma konfiguration för anslutningslagring som övriga Viks. Viks kontrollerar att anslutningen är yngre än 90 dagar vid varje läsning. Användare kan också koppla bort en arbetsyta i Viks och återkalla behörigheten hos Slack.
5. Installera och godkänn appen i varje arbetsyta enligt arbetsytans regler. Varje kollega som ska läsa Slack loggar sedan in med sitt eget Slack-konto från Viks. [Godkänna appar i en Slack-arbetsyta](https://slack.com/help/articles/360024269514-Manage-app-requests-for-your-workspace)

| Tillgång | User Token Scopes |
| --- | --- |
| Offentlig sökning och läsning från meddelandelänk | `search:read.public`, `channels:read`, `channels:history` |
| Privata kanaler, väljs av medlemmen | `search:read.private`, `groups:read`, `groups:history` |
| Vald DM-tråd, väljs av medlemmen | `im:read`, `im:history`, `mpim:read`, `mpim:history` |

## Verifiering i Claude

- Kör `slack_list_workspaces` och kontrollera att rätt namn och domän visas. Sök sedan efter ett känt offentligt testmeddelande med `slack_search_messages` i samma arbetsyta. Kontrollera att länken öppnar originalmeddelandet.
- Anslut samma testarbetsyta med en annan Viks-medlem. Bekräfta att vardera bara ser sina egna anslutningar och Slack-innehåll som den egna användaren får läsa. Verifiera att sökning utan privatval begränsas till offentliga kanaler.
- Aktivera tillvalet för DM. Använd **Kopiera länk** i Slack och be Claude läsa just den tråden med `slack_read_thread`. Kontrollera att en länk från en annan arbetsyta avvisas, att Slack kan neka en tråd användaren saknar rätt till och att frånkoppling i Viks stoppar vidare läsningar.
- Anslut en andra godkänd arbetsyta från samma Viks-konto. Välj mellan arbetsytorna i Claude och kontrollera att resultaten hör till vald arbetsyta.

Första versionen använder inloggning per arbetsyta. Den stöder vanliga arbetsytelänkar som `https://namn.slack.com/archives/…`. Privata kanaler kräver motsvarande godkännande. DM kan hämtas via en specifik meddelandelänk. Slack Connect-resultat där Slack svarar med ett annat arbetsyte-ID filtreras bort. Organisationsinstallation över flera arbetsytor och sökning bland DM ingår inte.
