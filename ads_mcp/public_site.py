"""Public, static app information. Does not read credentials or account data."""

from base64 import b64decode
from importlib.resources import files

from starlette.responses import Response

from ads_mcp.product_icons import PRODUCTS, product_icon, product_icon_assets

CONTACT_EMAIL = "info@viksannonsverktyg.se"
CONTACT_LINK = f'<a href="mailto:{CONTACT_EMAIL}">{CONTACT_EMAIL}</a>'

PORTAL_CSS = """
:root { color-scheme: light; --ink:#192e28; --muted:#4b6257; --paper:#f5f7f2; --line:#d7e2d9; --accent:#17523d; font: 16px/1.55 system-ui,sans-serif; }
* { box-sizing:border-box; }
body { margin:0; color:var(--ink); background:var(--paper); }
.shell { width:min(70rem, calc(100% - 2.5rem)); margin-inline:auto; }
header { background:#fff; border-bottom:1px solid var(--line); }
.top, nav, footer, .brand, .identity, .copy { display:flex; align-items:center; gap:0.85rem; flex-wrap:wrap; }
.top { justify-content:space-between; min-height:4.7rem; padding-block:.7rem; }
.brand { font-weight:750; text-decoration:none; color:var(--ink); }
.mark { display:inline-grid; place-items:center; width:2.2rem; height:2.2rem; border-radius:.6rem; font-weight:800; color:white; background:var(--accent); }
a { color:var(--accent); text-underline-offset:.18em; }
a:focus-visible, button:focus-visible, input:focus-visible, select:focus-visible, summary:focus-visible { outline:3px solid #287b63; outline-offset:3px; }
.skip { position:absolute; top:-5rem; }
.skip:focus { top:0; background:#fff; padding:.75rem; z-index:1; }
main { min-height:62vh; padding-block:2.5rem; }
h1, h2 { line-height:1.13; margin:0 0 .75rem; letter-spacing:-.025em; }
h1 { font-size:clamp(2rem,4vw,3rem); }
h2 { font-size:1.3rem; }
p { margin:.6rem 0 1rem; }
section { border:1px solid var(--line); border-radius:1rem; padding:1.4rem; margin-block:1rem; background:#fff; }
.hero { background:#132f27; color:#f8fdf8; padding:clamp(1.5rem,5vw,4.2rem); display:grid; grid-template-columns: 3fr 2fr; align-items:center; gap:2.5rem; }
.hero h1 { font-size:clamp(2.35rem,5.75vw,4.25rem); max-width:13ch; }
.hero p { max-width:40ch; color:#d5e8dc; }
.hero .btn { background:#cdf8c6; color:#123728; margin-top:.4rem; }
.hero a:not(.btn) { color:inherit; }
.hero .signup-note { font-size:.875rem; margin-bottom:0; }
.hero-workflow { border:1px solid #527165; border-radius:.75rem; background:#224036; padding:1.25rem; }
.hero-workflow h2 { font-size:1.15rem; }
.hero-workflow p { margin-bottom:0; }
.product-icon { display:inline-grid; place-items:center; flex:0 0 auto; width:2.65rem; height:2.65rem; border:1px solid #dce8df; border-radius:.7rem; background:#fff; }
.product-icon img { display:block; object-fit:contain; }
.channel-trademarks { display:block; color:var(--muted); font-size:.75rem; margin-top:.75rem; }
.grid { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:1rem; }
.admin-grid { grid-template-columns:repeat(3,minmax(0,1fr)); }
.grid section { margin:0; }
.channel-card { display:flex; flex-direction:column; gap:.9rem; min-width:0; padding:1.25rem; }
.channel-card__heading { display:grid; gap:.75rem; justify-items:start; }
.channel-card__heading h2 { margin:0; font-size:1.2rem; }
.channel-card__body { min-width:0; color:var(--muted); font-size:.92rem; }
.channel-card__body p { margin:0; }
.channel-card__body > :not(:first-child) { margin-top:.65rem; }
.channel-state { display:inline-block; border-radius:999px; padding:.2rem .65rem; background:#eef1ee; color:#3e5149; font-size:.82rem; font-weight:650; }
.channel-state--good { background:#e6f4e9; color:#24543d; }
.channel-state--warning { background:#f9eee0; color:#754524; }
.channel-accounts summary { margin-top:0; }
.channel-accounts ul { padding-inline-start:1.15rem; overflow-wrap:anywhere; }
.channel-accounts .google-account-list { list-style:none; margin:.45rem 0 0; padding:0; }
.google-account-list[tabindex] { max-height:15.75rem; overflow-y:auto; overscroll-behavior-y:contain; scrollbar-gutter:stable; }
.google-account-list:focus-visible { outline:2px solid currentColor; outline-offset:2px; }
.google-account-list li { display:flex; flex-wrap:wrap; align-items:baseline; gap:0 .6rem; min-height:2.25rem; padding:.35rem .4rem; border-bottom:1px solid currentColor; border-bottom-color:color-mix(in srgb, currentColor 18%, transparent); }
.google-account-name { font-weight:650; }
.google-account-id { white-space:nowrap; font-variant-numeric:tabular-nums; }
.channel-card__primary { margin-top:auto; }
.channel-card__primary :is(.btn,button) { text-align:center; }
.channel-card__secondary { min-height:1.4rem; font-size:.9rem; text-align:center; }
.channels-grid { align-items:start; }
.channel-card__primary .disconnect { color:var(--accent); background:white; border:1px solid #8ba99b; }
.channel-card__primary .disconnect:hover { background:#eff6f1; }
@media (min-width:841px) {
  .channel-card__body { min-height:3.8rem; }
}
@media (max-width: 840px) {
  .channels-grid { grid-template-columns:1fr; }
  .channel-card__secondary:empty { display:none; }
}
.getting-started { background:transparent; border:0; padding:1.5rem 0 0; }
.getting-started ol { padding-left:1.6rem; column-gap:3rem; }
.getting-started li::marker { font-weight:700; color:var(--accent); }
.product-overview { background:transparent; border:0; padding:1.5rem 0 0; }
.product-overview > p { color:var(--muted); }
.product-overview article { background:#fff; border:1px solid var(--line); border-radius:1rem; padding:1.25rem; }
.product-overview h3 { display:flex; align-items:center; gap:.7rem; min-height:2.65rem; margin:0 0 .6rem; font-size:1.12rem; }
.product-overview article p { color:var(--muted); margin:0; }
.btn, button { display:inline-block; min-height:2rem; background:#a7f3d0; color:#0c3025; border:1px solid #82dbb5; border-radius:.6rem; padding:.38rem .8rem; font:inherit; font-size:.84rem; font-weight:600; line-height:1.3; cursor:pointer; text-decoration:none; }
.btn[hidden], button[hidden] { display:none; }
@media (pointer:coarse) { .btn, button { min-height:2.5rem; } }
.btn:hover, button:hover { filter:brightness(.95); }
.subtle { border:0; background:transparent; color:var(--accent); padding:.25rem .4rem; }
[hidden] { display:none !important; }
.badge { border-radius:2rem; background:#e6efe4; color:#234539; padding:.2rem .65rem; font-size:.875rem; }
summary { cursor:pointer; margin-top:.4rem; color:var(--accent); }
input[readonly] { flex:1 1 17rem; min-width:0; max-width:100%; padding:.65rem; border:1px solid #9dae9f; border-radius:.45rem; color:var(--ink); font:inherit; }
#copy-status:not(:empty) { margin-top:.5rem; }
.table-wrap { overflow:auto; }
.draft-payload { white-space:pre-wrap; overflow-wrap:anywhere; background:var(--paper); padding:1rem; }
table { width:100%; border-collapse:collapse; text-align:left; }
th,td { padding:.65rem; border-bottom:1px solid var(--line); }
footer { border-top:1px solid var(--line); padding-block:1.25rem 2rem; font-size:.9rem; }
@media (max-width:680px) { .hero,.grid,.admin-grid,.channels-grid { grid-template-columns:1fr; } .hero { gap:1.25rem; } main { padding-block:1.4rem; } }
"""

PORTAL_JS = """
const copy = document.getElementById("copy-address");
const address = document.getElementById("mcp-address");
const status = document.getElementById("copy-status");
if (copy && address && status) {
  copy.hidden = false;
  copy.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(address.value);
      status.textContent = "Adressen är kopierad.";
    } catch {
      address.select();
      status.textContent = "Adressen är markerad. Kopiera den från textfältet.";
    }
  });
}
"""


def policy_page(title, eyebrow, summary, sections):
    return f"""<!doctype html>
<html lang="sv">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{title} · Viks Annonsverktyg</title>
  <meta name="description" content="{summary}">
  <link rel="stylesheet" href="/style.css">
  <link rel="icon" href="/favicon.ico">
  <meta name="theme-color" content="#12382f">
</head>
<body>
  <a class="skip" href="#main">Hoppa till innehåll</a>
  <header>
    <a class="brand" href="/"><span class="mark" aria-hidden="true">V</span>Viks Annonsverktyg</a>
    <nav aria-label="Huvudmeny">
      <a href="/">Om appen</a>
      <a href="/privacy.html">Integritet</a>
      <a href="/terms.html">Villkor</a>
    </nav>
  </header>
  <main id="main">
    <article class="document">
      <p class="eyebrow">{eyebrow}</p>
      <h1>{title}</h1>
      <p class="lead">{summary}</p>
      <p class="date">Uppdaterad <time datetime="2026-12-14">14 december 2026</time></p>
      {sections}
    </article>
  </main>
  <footer>
    <a class="brand" href="/">Viks Annonsverktyg</a>
    <p>Ett fristående verktyg för annonsering och spårning.</p>
    <nav aria-label="Sidfot">
      <a href="/privacy.html">Integritetspolicy</a>
      <a href="/terms.html">Användningsvillkor</a>
      {CONTACT_LINK}
    </nav>
  </footer>
</body>
</html>"""


PRIVACY_SECTIONS = f"""
<h2>1. Vem ansvarar för dina uppgifter?</h2>
<p>Operatören för Viks Annonsverktyg ansvarar för behandlingen av personuppgifter för medlemskap,
inloggning, användningsstatistik, säkerhet och support. Kontakta
{CONTACT_LINK} för frågor eller för att
utöva dina rättigheter.</p>
<p>När Viks behandlar personuppgifter från ett anslutet kundkonto på uppdrag av en organisation
bestämmer organisationen varför uppgifterna behandlas. Om Viks är personuppgiftsbiträde regleras
den behandlingen i ett biträdesavtal.</p>

<h2>2. Vilka uppgifter använder Viks och varför?</h2>
<ul>
  <li><strong>Medlemskap och inloggning.</strong> Viks använder din verifierade Google-identitet,
    e-postadress och åtkomststatus för att hantera medlemskap, granska åtkomstansökningar och
    skydda ditt konto. Viks lagrar uppgifter för sessioner och de behörigheter du ger appen.
    Du anger ditt Google-, LinkedIn- eller Meta-lösenord hos respektive leverantör.</li>
  <li><strong>Ändringsförslag.</strong> Viks sparar de konton, objekt, inställningar och värden som
    behövs för att visa ett förslag, knyta godkännandet till rätt användare, verkställa ändringen
    och kontrollera utfallet. Underlaget kan innehålla värden före och efter ändringen.</li>
  <li><strong>Drift och användningsstatistik.</strong> Tekniska loggar och feluppgifter används för
    drift, säkerhet och felsökning. Behöriga Viks-administratörer ser användarnas Google-adresser,
    antal anrop per produkt, aktiva dagar och senast aktiva datum i en 30-dagarsvy. Vyn räknar
    från första anropet och inkluderar fel. Själva statistiken sparar produktkategori och
    dagsräknare utan frågor, verktygsnamn, kundkonton eller svar.</li>
</ul>
<p>När du själv ingår avtal med Viks behandlar vi de uppgifter som behövs för att leverera den
avtalade tjänsten. För åtkomsthantering åt en kundorganisation, säkerhet, felsökning och
användningsstatistik har Viks ett berättigat intresse av att hålla tjänsten säker och fungerande
och förstå hur den används. Du kan invända mot behandling som bygger på berättigat intresse.
Uppgifter som krävs för en rättslig skyldighet behandlas när en sådan skyldighet gäller.
Godkännandet hos Google, LinkedIn, Snap eller Meta styr vilken åtkomst Viks får till den anslutna tjänsten.</p>

<h2>3. Vad läser och ändrar Viks i anslutna tjänster?</h2>
<ul>
  <li><strong>Google Ads.</strong> Viks kan läsa tillgängliga annonskonton, kampanjer, sökord,
    budgetar, resultat och konverteringsinställningar. Med rätt behörighet kan Viks förbereda och
    genomföra godkända ändringar i de funktioner som har aktiverats för kontot.</li>
  <li><strong>LinkedIn Ads.</strong> Viks kan läsa annonskonton, kampanjinställningar och
    resultat. Om du ger separat behörighet att läsa företagssidans inlägg kan Viks hämta
    publicerade organiska videoinlägg, inklusive text, titel, länk och identifierare, för att
    hitta rätt inlägg till ett annonsutkast. Uppgifterna kan ingå i verktygssvaret.
    Inläggsuppgifter kan också sparas i förslaget för granskning och kontroll före genomförande.
    Om du väljer att ladda upp en annonsbild skickar Viks bilden till LinkedIn.</li>
  <li><strong>Google Tag Manager och Google Analytics 4.</strong> Viks kan läsa din
    GTM-konfiguration och aggregerade GA4-rapporter. Köpdiagnosen kan sammanställa dessa
    med aggregerade Meta-signaler samt antal butiksordrar och testresultat som du själv anger.
    Testresultatet anger om händelse-ID:n matchar. GTM-anslutningen begär läsning och utkast samtidigt så att
    Viks kan skriva godkända ändringar till en arbetsyta i GTM. Om du väljer att validera en arbetsyta
    i Viks begärs ett separat Google-tillstånd för containerversioner. Det används för att köra GTM:s
    förhandsvisning och läsa resultatet av kompileringen. Om du väljer att publicera via Viks begärs
    ett separat Google-tillstånd för publicering av den sparade version som du har godkänt.</li>
  <li><strong>Google Search Console.</strong> Med separat läsbehörighet kan Viks läsa
    tillgängliga webbplatsegendomar, organiska sökfrågor och landningssidor,
    resultatmått, indexeringsstatus och uppgifter om webbplatskartor. Begärda uppgifter
    kan skickas till den AI-klient du använder.</li>
  <li><strong>Merchant Center.</strong> Viks kan läsa produkt-, frakt- och källuppgifter. Du kan
    godkänna stödda uppdateringar av produkter och frakt eller begära ny inläsning av en källa.</li>
  <li><strong>Google Sheets för Merchant Center.</strong> Google begär ett separat godkännande
    första gången det behövs. Behörigheten från Google omfattar de kalkylblad du har åtkomst
    till. Viks använder den här funktionen för att läsa den verifierade produktkällan och,
    efter ditt godkännande, ändra en befintlig textcell. Cellens värde före och efter förslaget
    kan skickas till din AI-klient och sparas i ändringsunderlaget.</li>
  <li><strong>Google Drive.</strong> Viks har en separat Drive-anslutning som begär läsåtkomst
    till Drive-filer som ditt Google-konto kan läsa. Verktygen använder mappar du länkar till
    Viks och deras undermappar. Mappnamn och identifierare sparas. Begärda filuppgifter och
    bildförhandsvisningar kan skickas till AI-klienten. För en överföring till Meta sparas valda
    filers namn, identifierare, versioner och innehållskontroller i förslaget. Efter ditt
    godkännande använder Viks filinnehållet tillfälligt och skickar det till det visade
    Meta-kontot. Om du ansluter Google Drive direkt i Claude hanteras den anslutningen separat.</li>
  <li><strong>Slack.</strong> Om du ansluter en Slack-arbetsyta sparar Viks arbetsytans namn,
    domän och ID samt ditt Slack-användar-ID och din krypterade åtkomst. Åtkomsten används i
    högst 90 dagar per anslutning. När du ber din AI-klient läsa Slack hämtar Viks relevanta
    meddelanden med din Slack-behörighet och skickar dem till AI-klienten. Dina val i Viks
    styr åtkomsten till privata kanaler och DM-länkar. Viks lagrar inte meddelandetexten.
    Du kan koppla bort varje arbetsyta i Viks och återkalla appens åtkomst i Slack.</li>
  <li><strong>Snapchat Ads.</strong> Snap ger en gemensam behörighet för att läsa och ändra
    annonsdata. Du godkänner varje ändring i Viks innan den skickas till Snap. Viks sparar förslag med konto, objekt-ID, namn, status, budget och ändringsunderlag för kontroll. Viks lagrar krypterade åtkomst- och förnyelsetoken för
    ditt medlemskonto och använder dem i högst 90 dagar. Kontonamn, ID, kampanjstatus,
    kampanjnamn, datum och resultat kan visas i din AI-klient på din begäran.
    Koppla bort i Min översikt för att radera den sparade anslutningen. Du kan också
    återkalla behörigheten hos Snap.</li>
  <li><strong>Meta Ads.</strong> När du ansluter Meta sparas en krypterad användartoken kopplad
    till ditt Viks-konto. Viks använder den för att läsa namn och ID på dina tillgängliga
    annonskonton och verifiera målkontot för ändringar och uppladdningar. Kontolistan kan visas i
    din översikt. Viks kan också hämta kampanjer, annonsuppsättningar, annonser, resultat och
    tillgängligt annonsmaterial samt läsa webbplatsspårningen på en annons, inklusive
    pixelidentifierare. Viks kan också läsa företagsportföljer, produktkataloger,
    produktstatus och importfel där din anslutning har åtkomst. Felprover kan innehålla
    produktens SKU och radnummer. För produkter som du bekräftar hanteras direkt i
    Meta kan Viks spara och genomföra en godkänd ändring av produktens titel,
    beskrivning eller varumärke. Uppgifter som du begär kan visas i din AI-klient.
    När du förhandsgranskar en ändring kan Viks spara kontot, berörda objekt och deras
    inställningar före och efter ändringen för godkännande och uppföljning. Det kan till exempel
    vara målgrupp, placering, annonsernas texter, medieidentifierare eller pixelinställningar.
    Vissa förhandskontroller skickar den föreslagna konfigurationen till Meta för teknisk
    validering. För tillgängliga annonskonton kan du välja och godkänna
    bildfiler i Viks uppladdningskort i Claude eller i webbläsaren. Filerna skickas till
    det valda annonskontots bildbibliotek. Godkända privata Drive-filer kan också överföras
    till kontots bild- eller videobibliotek. Viks behandlar filerna tillfälligt under
    uppladdningen och sparar filnamn, målkonto, filstatus, eventuella bildmått och
    returnerade medieidentifierare. Din AI-klient kan hämta status och medieidentifierare
    för uppladdningar som tillhör din användare.</li>
</ul>

<h2>4. Vilka tar emot uppgifter?</h2>
<p>Servern körs i Google Cloud. Firestore används för att spara bland annat anslutningar,
ändringsunderlag och användningsstatistik. Separata produktbehörigheter lagras krypterat.
Viks skickar de uppgifter som behövs för varje begäran till Googles, LinkedIns, Snaps, Metas eller Slacks API.</p>
<p>Behöriga Viks-administratörer kan se sparad anslutningsstatus, resultatkategorier från
anslutningstest, verktygsnamn, felkategori, svarstid, avvikande fältnamn och support- eller
förslags-ID för felsökning. När plattformen lämnar dem kan posten också innehålla
standardiserade felkoder och plattformens tekniska anropsreferens. Supportposterna kan kopplas till medlemmen och är separata
från den sammanräknade användningsstatistiken. Chattinnehåll, fältvärden från
avstämningen, övriga verktygsargument, annonsmaterial och åtkomsttoken sparas inte i supportposterna.
Ändringar av verktygsåtkomst och pilotroller loggas med ansvarig administratör.</p>
<p>Verktygsresultat och de uppgifter som behövs för att utföra anrop behandlas av den AI-klient
du ansluter. Om du använder Claude kan uppgifterna behandlas av Anthropic och finnas kvar i
chatten enligt avtalet och inställningarna för ditt Claude-konto. Viks säljer inte Google-data,
använder dem inte för personanpassad annonsinriktning och tränar inga generella AI-modeller med
dem. Viks användning och överföring av Google-data följer
<a href="https://developers.google.com/terms/api-services-user-data-policy">Googles datapolicy</a>,
inklusive kraven för Limited Use där de gäller.</p>
<p>Behandling hos leverantörer kan innebära överföring utanför EU/EES. När Viks ansvarar för
överföringen måste den ha stöd i GDPR, till exempel ett beslut om adekvat skyddsnivå eller
EU-kommissionens standardavtalsklausuler. Kontakta Viks via {CONTACT_LINK} för information om vilka skyddsåtgärder
som gäller för en viss överföring och hur du kan få en kopia. Om din organisation väljer och
avtalar om AI-klienten hanteras den klientens behandling också enligt organisationens avtal.</p>

<h2>5. Hur länge sparas uppgifterna?</h2>
<ul>
  <li><strong>Medlemskap och anslutningar.</strong> Medlemsuppgifter används så länge kontot
    behöver hanteras. När du kopplar bort en produkt tas den sparade åtkomsten för den
    anslutningen bort i Viks. Du kan återkalla appens tillstånd hos Google, LinkedIn, Snap eller Meta.</li>
  <li><strong>Ändringsunderlag och användningsstatistik.</strong> Statistiken visas för de
    senaste 30 dagarna. Vid läskontroller sparas status per produkt, tid för senaste lyckade läsning och antal problem i följd. Statistikposter och normala ändringsunderlag markeras för radering
    efter 30 dagar. Fysisk radering av markerade poster sker via Firestores tidsstyrda
    radering där den är aktiverad. Underlag för en ändring med oklart resultat kan behöva
    sparas tills utfallet har utretts, inom tillämpliga krav för datatypen.</li>
  <li><strong>Driftloggar och chattar.</strong> Driftloggar följer molnprojektets inställda
    lagringstider. Om du vill radera tidigare uppgifter från en chatt använder du
    AI-klientens egen funktion för det. Historik i annonskonton och hos andra anslutna
    tjänster hanteras där.</li>
  <li><strong>Support och åtkomsthistorik.</strong> Supportposter och anslutningstest
    markeras för radering efter 30 dagar. Ändringshistorik för verktygsåtkomst och
    pilotroller markeras efter 90 dagar. Markeringen används av Firestores tidsstyrda
    radering där den är aktiverad.</li>
</ul>
<p>Du kan koppla bort produkter från <a href="/mitt-konto">Min översikt</a> och återkalla
Google-åtkomst i <a href="https://myaccount.google.com/connections">ditt Google-konto</a>.
För att avsluta medlemskapet eller begära radering av uppgifter hos Viks skriver du till
{CONTACT_LINK}.</p>

<h3 id="radering-meta">Så tar du bort dina Meta-uppgifter hos Viks</h3>
<p>Välj <strong>Koppla bort</strong> under Meta Ads i <a href="/mitt-konto#meta-konton">Min översikt</a>
för att ta bort din sparade Meta-anslutning i Viks. Du kan återkalla tillståndet i
<a href="https://www.facebook.com/settings?tab=business_tools">Metas företagsintegrationer</a>.
Om du också vill begära radering av uppgifter från Meta-anslutningen som Viks har sparat,
till exempel uppladdningsunderlag, ändringsförslag eller supportposter, mejla
{CONTACT_LINK} från adressen du använder i Viks.
Ange vilka uppgifter begäran gäller. Bilder, videor och annonser hos Meta hanteras i
respektive annonskonto.</p>

<h2>6. Vilka rättigheter har du?</h2>
<p>Du kan begära tillgång, rättelse, radering, begränsning eller, när villkoren är uppfyllda,
dataportabilitet. Du kan invända mot behandling som grundas på berättigat intresse och
återkalla eventuellt samtycke för framtida behandling. Viks kan behöva kontrollera din identitet.
Ange vilket konto och vilka uppgifter begäran gäller. Skicka aldrig lösenord eller token.
Du kan klaga hos <a href="https://www.imy.se/">Integritetsskyddsmyndigheten</a>.</p>

<h2 id="kakor">7. Kakor och sessioner på Viks webbplats</h2>
<p>Webbplatsen använder nödvändiga kakor för inloggning och för att skydda anslutningsflödet.
Webbsessionen gäller i upp till åtta timmar och avslutas när du loggar ut. Viks räknar
verktygsanrop på servern för den användningsstatistik som beskrivs ovan.</p>
"""


TERMS_SECTIONS = f"""
<h2>1. Tjänsten och vem som får använda den</h2>
<p>Viks Annonsverktyg kopplar en MCP-kompatibel klient, till exempel Claude, till Google Ads,
LinkedIn Ads, Google Tag Manager, Google Analytics 4, Google Search Console, Merchant Center,
Google Sheets, Google Drive, Snapchat Ads och Meta Ads. Tillgängliga funktioner beror på vilka produkter
du har anslutit, din behörighet
hos respektive plattform och vilka ändringar som är aktiverade i Viks.</p>
<p>Använd endast kundkonton, webbplatser och material som du har rätt att hantera för detta
ändamål. Följ villkoren för de anslutna plattformarna och AI-klienten. Dela enbart material och
uppgifter som du har rätt att dela med de valda tjänsterna.</p>

<h2>2. Förhandsvisning, godkännande och genomförande</h2>
<p>Granska kontot, det berörda objektet, belopp, valuta och de visade ändringarna innan du
godkänner ett förslag. En förhandsvisning kan spara ett förslag i Viks. Ändringen genomförs
först efter det godkännande som Viks kräver för den aktuella åtgärden.
Godkännandet är knutet till den användare som tog fram förslaget. Där plattformen erbjuder
teknisk förhandskontroll kan Viks skicka konfigurationen för validering inför godkännandet.</p>
<ul>
  <li><strong>Google Ads.</strong> Kampanjer som skapas med Viks kampanjbyggare skapas pausade.
    Aktivering är en separat ändring som kan starta leverans och annonskostnader. Budget- och
    budändringar och nya aktiva sökord i befintliga annonsgrupper kan påverka leverans och
    kostnad när de genomförs. Google tillämpar sina regler för debitering och budget.</li>
  <li><strong>LinkedIn Ads.</strong> Nya kampanjer skapas pausade. Nya bildannonser skapas
    pausade och annonser från befintliga företagsvideor skapas som utkast. Du aktiverar
    leverans i LinkedIn Campaign Manager. Om du använder en separat bilduppladdningslänk
    skickas den valda bilden till LinkedIn när du skickar formuläret.</li>
  <li><strong>Meta Ads.</strong> Nya kampanjer, annonsuppsättningar och annonser skapas
    pausade efter godkännande. En separat Meta-aktivering kan starta leverans och annonskostnader.
    Granska budgeten och alla berörda objekt innan du godkänner aktiveringen.
    Granska ändringar av budget, målgrupper, placeringar, webbplatsspårning och
    annonsmaterial innan du godkänner dem. När Viks verifierar en pixel kontrollerar
    Viks vilken pixel Meta anger på annonsen. Händelser och konverteringsoptimering
    behöver kontrolleras separat. Ett godkänt bildbyte i en befintlig Instagram
    Reels-karusell kan skickas till Meta förutsatt att annonsen har en separat Reels-variant.
    Ändringar av material i befintliga annonser kan utlösa ny annonsgranskning hos Meta.
    När du godkänner en uppladdning överförs valda filer till det visade Meta-kontot.
    Det omfattar filer som du valt i uppladdningskortet eller i en ansluten Drive-mapp.</li>
  <li><strong>Snapchat Ads.</strong> Godkända ändringar kan påverka pågående leverans och kostnader. Nya kampanjer och annonser skapas pausade.</li>
  <li><strong>GTM och GA4.</strong> Godkända GTM-ändringar görs i en separat arbetsyta.
    Viks kan kontrollera arbetsytans kompilering när du har godkänt Googles versionstillstånd.
    Publicering av en sparad containerversion via Viks omfattar hela containern och kräver ett eget
    godkännande, även när du väljer en tidigare version för att återställa. GA4-verktygen har läsåtkomst.</li>
  <li><strong>Merchant Center och Sheets.</strong> Godkända ändringar kan påverka
    produktuppgifter, fraktvillkor och källceller. En ny flödesinläsning är en egen åtgärd.
    Kontrollera produktstatus efter att Google har bearbetat ändringen.</li>
</ul>

<h2>3. Rapportering och ansvar</h2>
<p>Rapporter och AI-genererade förslag kan innehålla fel och behöver bedömas utifrån källdata,
konto och period. Du ansvarar för de instruktioner, annonser och ändringar du godkänner och
för kostnaderna i de konton du förvaltar. Skydda inloggning och godkännandelänkar.
Om en åtgärd får ett oklart resultat använder du Viks status och kontrollerar utfallet
på plattformen innan du skickar in en ny ändring.</p>

<h2>4. Tillgänglighet och tredjepartstjänster</h2>
<p>Funktioner kan påverkas av plattformarnas tillgänglighet, API-regler och behörigheter.
Viks administratörer kan styra medlems- och verktygsåtkomst samt pausa enskilda verktyg.
Viks garanterar varken obruten drift eller ett visst annonsresultat. Villkoren begränsar
inga rättigheter som enligt tillämplig lag inte får avtalas bort.
<a href="/privacy.html">Integritetspolicyn</a> beskriver hur uppgifter behandlas.</p>

<h2>5. Konto, frånkoppling och kontakt</h2>
<p>Du kan koppla bort en produkt i <a href="/mitt-konto">Min översikt</a> och återkalla Viks
tillstånd hos den anslutna plattformen. För frågor om villkoren eller för att avsluta
medlemskapet, kontakta {CONTACT_LINK}.</p>
"""


PORTAL_ASSETS = files("ads_mcp").joinpath("portal_assets")
ASSETS = {
    **product_icon_assets(),
    "/favicon.ico": (
        b64decode(
            "AAABAAEAICAAAAEAIAAkAQAAFgAAAIlQTkcNChoKAAAADUlIRFIAAAAgAAAAIAgGAAAAc3p69AAAAOtJREFUeJxjYEAD3Jpy9eJBtv9pgUFmo9sHB6wi/Pa0shgdg+waMMuxOoLelsMwzeOcqDQxUJbDQ2HUAfgku1fM+48MiDUUGYDMoCgESDGMHEcTdMDRy+dIMhAZgPRS7IDA2lwUQ0F8aqglKREihwI+XxGrjmQHoMcrNp+h+56Y9EK0A4iJW1LTCskOIJS6yfE9SQ7AZwm55QXJDsBlEbm+J9kB2BIaMQmUag5AT2wgNjlZjyIHoIcCJb4nywHooUCJ78l2AHq8k5P4KHIACKMDcs0Z3A2SkeGAAW+WD3jHZFB0zQa8czqQ3XMASHhJdv03xdkAAAAASUVORK5CYII="
        ),
        "image/x-icon",
    ),
    "/portal.css": (PORTAL_CSS, "text/css"),
    "/portal.js": (PORTAL_JS, "text/javascript"),
    "/admin.css": (PORTAL_ASSETS.joinpath("admin.css").read_bytes(), "text/css"),
    "/produktmapp.css": (PORTAL_ASSETS.joinpath("produktmapp.css").read_bytes(), "text/css"),
    "/produktmapp.js": (PORTAL_ASSETS.joinpath("produktmapp.js").read_bytes(), "text/javascript"),
    "/privacy.html": (
        policy_page(
            "Integritetspolicy",
            "DINA UPPGIFTER",
            "Så behandlar Viks Annonsverktyg uppgifter när du använder tjänsten.",
            PRIVACY_SECTIONS,
        ),
        "text/html",
    ),
    "/terms.html": (
        policy_page(
            "Användningsvillkor",
            "ANVÄNDNING AV APPEN",
            "Villkor för att använda Viks Annonsverktyg och dess produktanslutningar.",
            TERMS_SECTIONS,
        ),
        "text/html",
    ),
    "/style.css": (
        '\n:root{--ink:#17352e;--muted:#50685f;--paper:#f6f7f1;--line:#d9dfd3;--accent:#d1ed81}*{box-sizing:border-box}html{scroll-behavior:smooth}body{margin:0;background:var(--paper);color:var(--ink);font-family:system-ui,-apple-system,"Segoe UI",sans-serif;line-height:1.65}a{color:inherit;text-underline-offset:4px}a:hover{color:#487027}a:focus-visible{outline:3px solid #6e911f;outline-offset:5px}.skip{position:absolute;top:-80px;left:16px;background:white;padding:10px;z-index:3}.skip:focus{top:12px}header,main,footer{max-width:1200px;margin:auto}header{padding:28px 40px;display:flex;align-items:center;justify-content:space-between;border-bottom:1px solid var(--line);gap:24px}.brand{display:flex;align-items:center;gap:10px;font-weight:750;letter-spacing:-.5px;text-decoration:none}.mark{display:grid;place-items:center;background:var(--ink);color:var(--accent);border-radius:10px;width:34px;height:34px}nav{display:flex;gap:24px;font-size:14px}nav a{text-decoration:none}main{padding:0 40px}.hero{padding:86px 0 76px;display:grid;grid-template-columns:1.2fr 1fr;gap:72px;align-items:center}.eyebrow{font-size:11px;font-weight:750;letter-spacing:2px;margin:0 0 20px;color:var(--muted)}h1,h2{line-height:1.12;letter-spacing:-1.7px;font-weight:620}h1{font-size:clamp(36px,4.5vw,57px);margin:0 0 28px}.lead{color:var(--muted);font-size:18px;line-height:1.75}.actions{display:flex;align-items:center;gap:24px;flex-wrap:wrap;margin-top:28px;font-size:14px}.button{background:var(--ink);color:white;border-radius:8px;padding:14px 18px;text-decoration:none;display:flex;gap:18px}.button:hover{background:#284e40;color:white}.flow{background:var(--ink);color:#f3f8eb;border-radius:22px;padding:30px}.flow .eyebrow{color:var(--accent)}.flow>div{display:flex;gap:18px;padding:20px 0;border-bottom:1px solid #496155}.flow b{color:var(--accent);font-size:12px;padding-top:4px}.flow span{font-size:21px;line-height:1.4}.flow small{display:block;font-size:13px;color:#c1d0c6;margin-top:7px}.flow-note{font-size:12px;color:#c1d0c6;margin:22px 0 0}.overview{padding:44px 0 64px;border-top:1px solid var(--line)}.columns{display:grid;grid-template-columns:repeat(3,1fr);gap:40px}.number{font-size:11px;color:var(--muted);letter-spacing:1px}h2{font-size:27px;letter-spacing:-.7px}.columns p,.contact p{color:var(--muted)}.note{border-radius:16px;background:#e8eedc;padding:36px;display:grid;grid-template-columns:1fr 1fr;gap:55px}.note h2{margin:0}.note p:last-child{margin:0}.contact{padding:56px 0 72px}.contact h2{font-size:24px}footer{padding:32px 40px;border-top:1px solid var(--line);font-size:13px;color:var(--muted)}footer nav{margin:20px 0}footer small{font-size:11px}.document{max-width:780px;padding:70px 0 80px;margin:0 auto}.document h1{font-size:48px}.document h2{font-size:25px;margin:40px 0 16px}.document p,.document li{color:#40594f}.document li{margin:12px 0}.date{font-size:13px}.document .lead{font-size:19px}.document a{overflow-wrap:anywhere}@media(max-width:760px){header{padding:20px;flex-wrap:wrap}nav{gap:18px}main{padding:0 22px}.hero{grid-template-columns:1fr;padding:48px 0;gap:32px}.columns{grid-template-columns:1fr;gap:24px}.columns h2{margin:12px 0}.note{grid-template-columns:1fr;gap:20px;padding:26px}.document{padding-top:44px}.document h1{font-size:38px}footer{padding:28px 22px}.contact a{overflow-wrap:anywhere}}@media(prefers-reduced-motion:reduce){html{scroll-behavior:auto}}\n',
        "text/css",
    ),
}


PRODUCT_OVERVIEW = {
    "snapchat": (
        "Granska resultat, ändra dagsbudget, pausa och skapa pausade kampanjer och annonser "
        "med befintliga kreativ. Godkänn varje ändring i Viks."
    ),
    "google": (
        "Analysera kampanjer och sökord. Bygg pausade sökkampanjer och Performance Max "
        "med Merchant Center-flöde. Förhandsgranska bland annat nya sökord, bud, budgetar "
        "och textbyten i befintliga Performance Max-kampanjer."
    ),
    "meta": (
        "Rapportera och felsök leverans. Bygg pausade kampanjer, annonsuppsättningar och "
        "annonser. Förhandsgranska ändringar av budget, målgrupp, placering och annonsmaterial, "
        "inklusive bildbyten i karuseller som stöds. Kontrollera och lägg till webbplatspixel där Meta tillåter det."
    ),
    "linkedin": (
        "Läs kampanjresultat. Skapa pausade kampanjer och bildannonser eller använd ett "
        "befintligt videoinlägg från företagssidan i ett annonsutkast, där behörigheten räcker."
    ),
    "merchant": (
        "Spåra produktfel till datakällan. Förhandsgranska stödda rättningar av produkter, "
        "frakt eller befintliga textceller i en verifierad Sheets-källa. Begär ny flödesinläsning."
    ),
    "gtm": (
        "Granska taggar, triggers och variabler. Gör godkända ändringar i en arbetsyta "
        "och publicera godkända versioner. Felsök köp med publicerad GTM, GA4 och Meta."
    ),
    "ga4": "Läs aggregerade rapporter om trafik, landningssidor och nyckelhändelser.",
    "gsc": "Läs organisk sökdata, kontrollera indexeringsstatus och se webbplatskartor.",
    "drive": (
        "Hitta och förhandsgranska material i privata Drive-mappar som du har länkat. "
        "Överför valda bilder eller videor till rätt Meta-annonskonto efter ditt godkännande."
    ),
}


async def homepage(request):
    from starlette.concurrency import run_in_threadpool
    from ads_mcp.connections import page, session

    try:
        user = await run_in_threadpool(session, request)
    except Exception:
        user = None
    action = (
        '<a class="btn" href="/mitt-konto">Öppna min översikt</a>'
        if user
        else '<a class="btn" href="/anslutningar/google?till=/mitt-konto">Skapa konto</a>'
    )
    signup_note = (
        "" if user else '<p class="signup-note">Vi granskar ansökningar om extern åtkomst efter registrering.</p>'
    )
    products = "".join(
        f"<article><h3>{product_icon(key)}{PRODUCTS[key][0]}</h3><p>{description}</p></article>"
        for key, description in PRODUCT_OVERVIEW.items()
    )
    return page(
        '<section class="hero"><div><h1>Annonser och spårning i Claude</h1>'
        "<p>Analysera annonser, felsök spårningen och förbered ändringar i samma chatt. "
        "Viks använder dina behörigheter i de konton du ansluter.</p>"
        + action
        + signup_note
        + '<p><a href="#produkter">Se alla kopplingar</a></p></div>'
        '<aside class="hero-workflow"><h2>Granska innan en ändring genomförs</h2>'
        '<p>Be Claude ta fram en förhandsvisning. I Viks ser du vilket konto och vilka '
        'inställningar som berörs. Efter ditt godkännande kan Claude genomföra ändringen '
        'och kontrollera resultatet där plattformen stöder det.</p></aside></section>'
        '<section class="product-overview" id="produkter"><h2>Vad du kan göra i Viks</h2>'
        '<p>Verktygen som visas för dig beror på dina anslutningar och behörigheter.</p>'
        f'<div class="grid">{products}</div></section>'
        '<section class="getting-started"><h2>Så kommer du igång</h2>'
        '<ol class="grid admin-grid"><li><strong>Logga in med Google</strong><p>Använd ditt Google-konto för att skapa ett konto hos Viks eller logga in.</p></li>'
        "<li><strong>Anslut dina produkter</strong><p>Välj de produkter du vill använda från din översikt.</p></li>"
        "<li><strong>Lägg till verktyget i Claude</strong><p>Kopiera adressen från din översikt. Skriv sedan Testa vADS i Claude för att kontrollera dina anslutningar.</p></li></ol>"
        "</section>"
        "<section><h2>För Viks-administratörer</h2>"
        "<p>Se var användare fastnar och felsök anslutningar från adminvyn. Där kan du också "
        "hantera medlemmar, pilotåtkomst och vilka verktyg som är tillgängliga.</p></section>",
        title="Annonser och spårning i Claude",
        user=user,
        landing=True,
        google_site_verification="Pueu-BxDE9Q8Ho1CLnDW4t1czkIy4kZTAXoCFedHwbg",
    )


def register_public_site_routes(mcp):
    from ads_mcp.runtime import version_page

    mcp.custom_route("/", methods=["GET"])(homepage)
    mcp.custom_route("/status/version", methods=["GET"])(version_page)
    for path, (body, media_type) in ASSETS.items():

        def make_handler(content, content_type):
            async def serve(request):
                return Response(
                    content,
                    media_type=content_type,
                    headers={
                        "Cache-Control": "public, max-age=300",
                        "X-Content-Type-Options": "nosniff",
                        "Content-Security-Policy": "default-src 'none'; style-src 'self'; img-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'",
                    },
                )

            return serve

        mcp.custom_route(path, methods=["GET"])(make_handler(body, media_type))
