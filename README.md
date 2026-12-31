# AUX Stat — AC Freedom fogyasztási riportok

Önálló Python-program Windowsra, az AC Freedom / AUX Cloud fogyasztási adatainak
lekérdezésére. Bejelentkezik, felderíti az eszközöket, majd a kiválasztott eszköz
fogyasztását alapértelmezésben a telepítési dátumtól, **2026-09-16-tól**, a mai napig olvassa be napi
bontásban. Nem változtatja a klíma
beállításait és nem töröl adatot.

A program az AC Freedom 4.1.3 alkalmazás c0620000 termékhez tartozó
fogyasztási képernyőjének AUX-riportjait használja. A protokollt az alkalmazás
kódjának elemzésével azonosítottuk; a szeptemberi havi és éves felhőválaszok
összevetése is megtörtént. Más eszközöknél és időszakoknál az eredményeket
érdemes az alkalmazás megfelelő fogyasztási nézetével ellenőrizni.

Helyben CSV-exportot készít; GitHub Actionsből kézzel vagy hetente kétszer futtatható,
és HTML e-mailben is elküldi a heti összesítést Ft-becsléssel, a napi grafikont,
az óránkénti hőtérképet, a havi összevetést és a CSV-mellékletet. Hőmérsékleti
adattal a klíma saját hőmérsékletfüggéséből megmutatja, mennyi a heti változásból
az időjárás és mennyi a használat, és 7 napos fogyasztás- és Ft-előrejelzést is ad.

## Automatikus kódellenőrzés

A [Forráskód ellenőrzése](https://github.com/ak91hu/aux-stat/actions/workflows/ci.yml)
pipeline minden `main` ágra történő push és az ágra nyitott pull request esetén
lefuttatja a teszteket Python 3.11-en és a legfrissebb stabil Python 3-on.
Kézzel is indítható, secretek nélkül; nem kérdez fogyasztást és nem küld e-mailt.

## GitHub Actions és heti e-mail

A repository: [ak91hu/aux-stat](https://github.com/ak91hu/aux-stat).

1. A [repository Secrets beállításaiban](https://github.com/ak91hu/aux-stat/settings/secrets/actions)
   add meg az `ACFREEDOM_USERNAME` és `ACFREEDOM_PASSWORD` secreteket.
2. Az e-mailhez szükséges secretek: `EMAIL_TO`, `EMAIL_FROM`,
   `SMTP_USERNAME`, `SMTP_PASSWORD`. Az `SMTP_HOST` és `SMTP_PORT` secretként
   vagy repository variable-ként is megadható; az alapértelmezett port `587`.
3. Több klímánál az `ACFREEDOM_DEVICE` repository variable értéke legyen a
   pontos eszköznév vagy endpointId. Az `ACFREEDOM_REGION` alapértéke `eu`.
4. Az [Actions → AUX napi fogyasztás](https://github.com/ak91hu/aux-stat/actions/workflows/energy.yml)
   oldalon válaszd a **Run workflow** lehetőséget a `main` ágon.
   Az emailes workflow mindig `2026-09-16`-tól a mai napig kérdez.
5. Opcionális repository variable-ök:
   - `ENERGY_PRICE_HUF_PER_KWH`: saját bruttó áramár Ft/kWh-ban, például a
     számládon szereplő területi A1 ár vagy a külön mért H-tarifa ára.
     Üresen a riport a rezsicsökkentett A1 árral (36 Ft/kWh) és a keret feletti
     árral (70,10 Ft/kWh) is becsül.
   - `WEATHER_LATITUDE` és `WEATHER_LONGITUDE`: a település közelítő koordinátái
     (például `47.50` és `19.04`). Megadásuk esetén a riport az Open-Meteo
     napi hőmérsékletéből (az utolsó 91 nap és 7 napos előrejelzés, egy kérésben)
     megtanulja a klíma hőmérsékletfüggését, és ebből a heti változást időjárási és
     használati részre bontja, valamint a következő 7 napra kWh- és Ft-előrejelzést készít.
     Ehhez a koordináták az Open-Meteo szolgáltatáshoz kerülnek; elég a
     település, pontos cím nem kell.

A workflow **szerdán és vasárnap 00:00-kor, Europe/Budapest időzóna szerint**
indul (az adott nap kezdetén), a téli és nyári időszámítást követve. A kézi indítás is elérhető; a push nem indít fogyasztáslekérést.
Az új repóban a secreteket külön kell beállítani: a forráskód feltöltése
nem másolja át másik repó belépési vagy SMTP-adatait.

A **Csak tesztek** mód felhőbejelentkezés és e-mail-küldés nélkül fut.
Normál futásnál az eredmények az `aux-energy-...` artifactban tölthetők le
7 napig.

Az AUX logós HTML e-mail felépítése, fentről lefelé:

A levél minden adatjelölése egyetlen kék színskálát használ (világostól a
sötét AUX-kékig), a szövegek szürkék; külön figyelmeztető szín csak a
lekérdezési hibát jelöli.

- **Fejléc:** az utolsó 7 lezárt nap fogyasztása kWh-ban és becsült forintban,
  a heti változás és a telepítés óta ismert összeg, alul apró betűvel a számolt ár.
  Hőmérsékleti adatnál két rövid sor foglalja össze, mennyi a heti változásból az
  időjárás és mennyi a használat (például „Ebből kb. +17,2 kWh a hidegebb idő,
  kb. +7,2 kWh a több használat miatt”), és szokásos volt-e a hét az időjárást
  figyelembe véve.
- **A legfontosabb számok:** csempéken a tegnapi nap, a következő 7 nap és a hónap
  végéig várható fogyasztás, a bekapcsolt órák (az előző héttel), egy bekapcsolt óra
  átlagfogyasztása, és hogy a 30 napos átlag a háztartás napi 6,91 kWh-s kedvezményes
  keretének hány százaléka. A hónap végi becslés az eddig mért összeg, plusz az
  előrejelzett napok; az azon túli napokra az előrejelzés napi átlagával (előrejelzés
  nélkül az utolsó 7 nap átlagával) számol. Csak hiánytalanul mért hónapnál jelenik meg.
- **Heti összehasonlítás:** a két hét sávdiagramon, dátumtartománnyal és a mért
  napok számával. Hőmérsékleti adat esetén lépcsős sávokkal (előző hét →
  időjárás hatása → használat hatása → utolsó hét), alatta az adott hét
  időjárásában szokásos tartomány ugyanazon a skálán: ha az utolsó hét sávja
  ebben véget ér, szokásos hét volt. Az időjárás hatása a két hét hőmérsékletéből
  számolt szokásos fogyasztás különbsége, a használat minden más (bekapcsolt
  órák, beállított hőfok, véletlen ingadozás). Csak két teljesen mért hét
  hasonlítható össze; nulla előző heti összegnél csak kWh-eltérés számítható.
- **Előrejelzés · következő 7 nap:** napi várható kWh az Open-Meteo
  hőmérséklet-előrejelzéséből, HTML-sávokkal (képek nélkül is látszik), alatta
  az összeg Ft-becsléssel, a valószínű tartomány és az összevetés az utolsó 7
  nappal. A becsült értékek egy tizedesre kerekítve, „kb.” jelöléssel szerepelnek.
- **Mennyit számít az időjárás?** Szövegesen: hány fok napi átlaghőmérséklet
  alatt kezd fűteni (felett hűteni), egy fokkal hidegebb napon hány kWh-val és
  forinttal fogyaszt többet, mennyi enyhe időben, és a heti fogyasztás
  változásainak hány százaléka magyarázható az időjárással. Alatta heti
  oszlopdiagram: hetente a tényleges fogyasztás, sötét vonással az adott hét
  időjárásában szokásos érték, halvány sávval a szokásos ingadozás, szaggatott
  oszloppal a következő 7 nap; az oszlopok alatt a hét átlaghőmérséklete.
  A modell az ASHRAE Guideline 14 töréspontos regressziója
  (3P fűtési, 3P hűtési vagy 5P, a formát BIC választja), a klíma saját, legfeljebb
  90 napos napi adataiból, az értékelt hét nélkül. Csak legalább 21 mért napnál,
  legalább 5 °C hőmérséklet-tartománynál, és ha a 7 napos összegekre R² ≥ 0,5,
  jelenik meg; különben a riport ezeket a részeket kihagyja. A küszöb azért heti,
  mert a riport heti összegeket értékel, és a napi szokások (például a kikapcsolt
  napok) egy héten belül kiegyenlítődnek: valós adaton a napi R² 0,23, a heti 0,69
  volt. A szokásos sáv a napi szóródásból számolt kb. 80%-os tartomány; valós
  adaton ez egyezett a heti eltérések tényleges 10–90%-os tartományával.
- **Mikor volt bekapcsolva a klíma?** GitHub-stílusú rács az utolsó 14 lezárt
  napról: soronként egy nap, oszloponként egy óra, a négyzet színe az abban az
  órában mért fogyasztás. Akkor
  jelenik meg, ha a futás `--hourly-days` kapcsolóval óránkénti adatot is kért.
  Egy óra akkor számít bekapcsoltnak, ha volt fogyasztása; a felhő a többi órát
  nem adja vissza, és az óránkénti értékek összege a napi fogyasztás. Alatta az
  átlagos nap óránként és a négy napszak aránya.
- **A hét napjai:** a hét napjainak átlagos fogyasztása az utolsó 8 hétből.
- **Aktivitási naptár:** a GitHub activity graph mintájára az elmúlt 52 hét
  minden napja egy négyzet (oszloponként egy hét, hétfőtől vasárnapig), a szín a
  napi fogyasztás sávja (nem ment, ≤ 2, 2–5, 5–8, > 8 kWh). A telepítés előtti napok
  halvány, a hiányzó adatú napok erősebb kerettel látszanak. A két félév egymás alatt van,
  hogy a hónapnevek elférjenek; a régebbi csak akkor jelenik meg, ha van adata.
- **Napi grafikon:** az utolsó 31 lezárt nap oszlopai (az utolsó 7 nap
  sötétebb), 7 napos mozgóátlag, szaggatott 30 napos átlagvonal és a legnagyobb
  nap értéke. Hőmérsékleti adatnál alatta külön panel mutatja a napi
  átlaghőmérsékletet (nincs második y-tengely).
- **Napi értékek az utolsó 30 napból:** átlag (Ft/nap becsléssel), medián,
  legnagyobb és legkisebb használati nap, valamint hogy hány napon ment a klíma.
- **Napok megoszlása:** az utolsó 30 napból hány nap esett az egyes fogyasztási sávokba.
- **További statisztikák:** a 30 napos átlag változása az azelőtti 30 naphoz képest (ha
  mindkettőből legalább 25 nap mért), a telepítés óta számolt napi átlag, a hétköznapok és
  hétvégék átlaga (8 hét), a napi 6,91 kWh-s keretet egymaga túllépő napok száma, a napi
  működési idő, a napi bekapcsolások száma és a leghosszabb egyhuzamban futott idő
  (14 nap, órás felbontással), valamint a leghidegebb nap fogyasztása.
- **Havi fogyasztás:** az aktuális hónap eddigi összege az előző hónap azonos
  napjaihoz mérve, az előző hónap teljes összege és havi sávok kWh/nap értékkel.
- **Rekordok a telepítés óta:** a legnagyobb nap, a legnagyobb egymást követő 7 nap,
  a legnagyobb óra (utolsó 14 nap) és a leghosszabb megszakítás nélküli használat.
- **Legutóbbi 14 nap:** táblázat a hét napjával, átlaghőmérséklettel, arányos sávval és
  a bekapcsolt időszakokkal (például „3 óra · 7–8, 17–19 óra között”), a legfrissebb
  nappal kezdve.
- **Készenlét:** a napi 0,1 kWh alatti fogyasztás nem számít használatnak (a mérő
  legkisebb lépése 0,03 kWh). Az összegekben és átlagokban benne marad, de a
  bekapcsolt napok, órák, a sorozat és a legkisebb használati nap kihagyja.
- **Hiányzó napok:** csak akkor jelenik meg, ha van ilyen, a dátumok felsorolásával.
- **Magyarázat:** csak a riportban ténylegesen előforduló adatállapotokhoz.

A mai, még tartó nap minden számításból kimarad; ha már van fogyasztása,
„ma eddig” megjegyzésként szerepel. Éjféli futásnál így nem jelenik meg üres
részleges nap. A Ft-becslés bruttó lakossági áron számol (MVM Next, 2026. november:
rezsicsökkentett A1 36 Ft/kWh, területtől függően 35,3–36,4 Ft/kWh; a
2523 kWh/év keret felett 70,104 Ft/kWh). A keretet a szolgáltató naparányosan,
napi 6,91 kWh-val számolja az egész háztartásra, ezért a riport mindkét árral
becsül; a számolt ár apró betűvel a fejlécben és a láblécben is szerepel.
A havi alapdíjat nem tartalmazza.

A tárgy formátuma: `AUX Aura energiariport • nov. 15–21.: 32,50 kWh (↓ 9,25%) • összesen: 190,44 kWh`.
Az „összesen” a telepítés óta ismert teljes fogyasztás a mai részleges adattal;
mérési adat nélkül „összesen: ismeretlen” szerepel. A dátumok magyar formátumúak.
A logó és a grafikonok beágyazott képek, külső letöltés nélkül; képek nélkül is
olvasható a számok többsége. A grafikonok telefonszélességre készülnek, a jelmagyarázatuk
szövegként a kép alatt áll, a számok és mértékegységeik pedig nem törhetnek külön sorba. A grafikonok 64 színű palettás PNG-k: ugyanolyan
élesek, de harmadannyi helyet foglalnak, így a teljes levél kb. fele akkora. A CSV és a szöveges változat a teljes adatsort megőrzi.
A workflow a felhőbejelentkezés előtt ellenőrzi a szükséges beállításokat,
és hiány esetén csak a hiányzó változók nevét írja ki. Sikertelen
levélküldés hibássá teszi a workflow-t. Ha az időjárási szolgáltatás nem
érhető el, kétszer újrapróbálja, majd a riport hőmérséklet nélkül készül el; a hiba
oka a naplóba kerül.

Részletes beállítás és SMTP-példa: **[GITHUB.md](GITHUB.md)**.

## Online dashboard (Render)

A `dashboard.py` ugyanezeket a számokat interaktív weboldalon mutatja. Az oldalon
nincs kép: minden grafikon a böngészőben, SVG-ként rajzolt élő diagram
(`assets/dashboard.js`, külső könyvtár és külső kérés nélkül).

- Rámutatva, koppintva vagy fókusz után a nyílbillentyűkkel minden oszlop, pont és
  négyzet pontos értéke és Ft-becslése megjelenik.
- A **kWh / Ft** kapcsoló az összes diagram egységét váltja, a **30 nap / 90 nap /
  Teljes időszak** választó a napi adatok szakaszát (összegek, napi grafikon, a hét
  napjai, napi lista, napok megoszlása) szűri.
- Minden diagram átváltható **táblázatra**, és **nagyítható** teljes ablakra.
- Az e-mailen felül: rendezhető napi lista a szokásostól való eltéréssel, hőmérséklet–fogyasztás
  pontdiagram, a hónap halmozott fogyasztása az előző hónaphoz mérve a várható
  folytatással, a 30 napos átlag alakulása, a napi működési idő diagramja és a mai nap
  eddigi fogyasztása. A **További statisztikák** ugyanazokat a számokat mutatja, mint az e-mail.
- Mobilon is használható, és követi az eszköz világos vagy sötét témáját.

Az adatokat magától kéri le az AUX felhőből (alapértelmezésben óránként, illetve
megnyitáskor, ha régebbiek), a **Frissítés most** gomb pedig azonnali lekérést indít
(legfeljebb 5 percenként). A napi adatsor CSV-ben letölthető.
Az oldal nyilvános, belépés nem kell; a keresők indexelését letiltja.

Beállítás egyszer, a GitHub-secretek újragépelése nélkül:

1. Rendernél: **Account Settings → API Keys → Create API Key**, és engedélyezd a
   Render GitHub-alkalmazásnak a repository elérését.
2. A repository Secrets fülén vedd fel a `RENDER_API_KEY` secretet (az előbbi kulcs).
3. Indítsd el az **Actions → Render dashboard beállítása** workflow-t. Első futáskor
   létrehozza az `aux-stat-dashboard` szolgáltatást (Free, Frankfurt), és átadja neki
   az `ACFREEDOM_*` secreteket, valamint az ár- és
   időjárás-változókat. Később futtatva frissíti ezeket, és újratelepít. A futás
   összegzése mutatja a dashboard címét.

A **Dashboard napi időjárása** workflow minden nap 4:10-kor (magyar idő szerint) lekéri a
hőmérsékleteket, átadja a Rendernek a `WEATHER_TEMPERATURES` változóban, és
újratelepíti a dashboardot. Erre azért van szükség, mert az Open-Meteo napi kerete
a Render közösen használt címén gyakran betelik; a dashboard akkor használja, amikor a
saját lekérése nem sikerül. Időjárás-változók nélkül a workflow kimarad. A **Render
dashboard beállítása** törli ezt a változót, ezért utána indítsd el ezt is kézzel.

Kézi beállítás a Render felületén, a `render.yaml` alapján:

1. [Render](https://dashboard.render.com/) → **New → Blueprint**, kapcsold össze
   a GitHub-fiókot, és válaszd ezt a repositoryt. A `render.yaml` egy ingyenes
   (Free) Python web service-t hoz létre `aux-stat-dashboard` néven, Frankfurtban.
2. A létrehozáskor kért értékek:

| Változó | Érték |
| --- | --- |
| ACFREEDOM_USERNAME, ACFREEDOM_PASSWORD | Ugyanazok, mint a GitHub-secretek. |
| ACFREEDOM_DEVICE | Több klímánál az eszköznév vagy endpointId, egyébként üresen hagyható. |
| ENERGY_PRICE_HUF_PER_KWH, WEATHER_LATITUDE, WEATHER_LONGITUDE | Opcionális, ugyanúgy, mint a GitHub-változók. |

3. A címe `https://aux-stat-dashboard.onrender.com` (foglalt név esetén a Render
   által adott cím).

A Free csomag 15 perc tétlenség után leállítja a szolgáltatást; ilyenkor az első
megnyitás kb. egy percig ébreszti, majd 1–2 percig tölti le a teljes időszakot
(addig egy animált, önfrissülő betöltőképernyő látszik). Az adatok csak a
memóriában és ideiglenes könyvtárban vannak, újraindításkor újra lekéri őket.
Sikertelen lekérésnél a korábbi adatok maradnak. Ez az időjárásra is igaz: ha az
Open-Meteo nem válaszol, az utolsó sikeres hőmérsékletek látszanak, a hiba oka pedig
a naplóban, elavult hőmérsékleteknél a lap tetején is olvasható. A `main` ágra küldött push
után a Render automatikusan újratelepít. Helyben: `python dashboard.py`,
majd http://localhost:8000/.

## Windowsos indítás

GitLabon titkos változókkal, kézzel indítható pipeline-ban is futtatható:
**[GitLab beállítási útmutató](GITLAB.md)**. A Windowsos START.bat továbbra is használható.

1. Töltsd le és csomagold ki a [forráskódot](https://github.com/ak91hu/aux-stat/archive/refs/heads/main.zip).
   Python 3.11 vagy újabb verzió szükséges a `py` Python Launcherrel.
2. Kattints duplán a **START.bat** fájlra. Első alkalommal létrehozza a `.venv`
   környezetet és telepíti a függőségeket; rendszergazdai jogosultság nem kell.
3. Az első kérdésnél közvetlenül megadhatod az AC Freedom e-mail-címét vagy
   telefonszámát. A régi `email` / `phone` választás is működik.
4. Add meg a jelszót. Gépelés közben nem látszik, és nem kerül fájlba.
5. Több eszköznél válassz sorszámot; egy eszköznél automatikus a kiválasztás.
6. A dátumokat automatikusan választja: **2026-09-16-tól**, a klíma telepítésének
   napjától, a mai napig minden nap bekerül az `energy_daily.csv` fájlba.
   A jelszón és több eszköznél az eszközválasztáson
   kívül nem kér további adatot.

A régió alapértelmezésben Európa. A program először az érintett hónapok napi
összesítéseit kéri le, majd a hiányzó napokat külön napi riportból is megpróbálja
beolvasni. A mai naphoz a napi riport lezárt óráit összegzi. A kérések között
1 másodperc szünet van. Az aktuális munkamenet, jelszó és eszközkulcs nem kerül
mentésre. Jogosultsági, munkamenet-, gyakorisági vagy HTTP 5xx hibánál megáll.

## PowerShell

```powershell
git clone https://github.com/ak91hu/aux-stat.git
cd aux-stat
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe acfreedom_energy_probe.py
```

Csak az éves nézet:

```powershell
.\.venv\Scripts\python.exe acfreedom_energy_probe.py --view year --end 2026-10-01
```

Szeptemberi havi fogyasztás:

```powershell
.\.venv\Scripts\python.exe acfreedom_energy_probe.py --view month --end 2026-09-30
```

Alapértelmezett napi bontásnál a `--start` és `--end` valódi, mindkét végén
beleértett intervallumot jelöl. Például:

```powershell
.\.venv\Scripts\python.exe acfreedom_energy_probe.py --start 2026-09-16 --end 2026-09-30
```

Az explicit `--view year|month|day|all` az app megfelelő nézetét adja; ezeknél az
`--end` a vizsgált dátum, és a teljes év/hónap/nap kerül lekérdezésre. A fenti
havi parancs ezért egész szeptembert kérdezi le. A helyi indítás egyszeri
lekérdezést végez; a heti automatizálást a GitHub Actions workflow adja.

További kapcsolók: `--region eu|usa|cn|rus`, `--kind email|phone`, `--username`,
`--device "AUX Aura"`, `--list-only`, `--output C:\ACFreedomResults`,
`--timezone Europe/Budapest`, `--hourly-days 14`. Jelszóhoz nincs parancssori kapcsoló.
A `--hourly-days N` az utolsó N lezárt naphoz napi riportot is kér, és az
óránkénti értékeket az `energy_hourly.csv` fájlba menti. Ez napi egy
további kérést jelent; alapértelmezésben ki van kapcsolva, a GitHub-workflow 14 napot kér.

## Eredmények

Minden futás külön könyvtárba kerül:

```text
output\20261001_123456_123456\
    summary.json
    devices.json
    energy_daily.csv        # alapértelmezett napi bontás, minden dátum sorával
    energy_hourly.csv       # csak --hourly-days esetén: date;hour;consumption_kwh
    energy_points.csv       # csak felismert fogyasztási adat esetén
    raw\
        aux_year.json
        aux_month.json
        aux_day.json
```

A napi CSV oszlopai: `date`, `consumption_kwh`, `status`, `source`, `partial`.
A kWh értékek teljes pontossággal kerülnek bele. Minden dátum szerepel, a hiányzó
fogyasztás üres; a `reported` ismert napi érték, a `partial` a mai nap eddigi
lezárt óráinak összege. A `no_data` hiányzó rekord, a `query_error` kérési hiba,
a `not_queried` megszakítás miatt még le nem kérdezett dátum.

A **summary.json** `daily` része tartalmazza az ismert/hiányzó napok számát és az
ismert adatok összegét. Ez csak teljes adatkészlet esetén teljes időszaki összeg;
a mai nap befejezetlen. A `queries` elemei tartalmazzák a riportot, a hibakódot, az
adatpontok számát és, ha van adat, a `total_kwh` értéket. A CSV UTF-8 BOM kódolású,
pontosvesszővel tagolt. A program a felismerhető hitelesítési és eszközazonosító
mezőket kitakarja a mentésekben. A nyers válaszok megmaradnak elemzéshez.

Az éves, havi és napi összeg külön nézet: ezeket nem szabad egymással összeadni.
Az éves riport havi, a havi riport napi, a napi riport óránkénti adatokat ad.
A `tenelec` értékeket az app fogyasztási képernyője közvetlenül kWh-ként kezeli;
a program ugyanígy összegzi a megfelelő időbeli rekeszeket. Ismétlődő rekesznél
az utolsó érték számít, ahogy az appban is. A `table.total` nem fogyasztási összeg.

Az app az aktuális hónap nézetéből kihagyja a mai napot, az aktuális napi nézetből
a még be nem fejezett órát és az éves nézetből a jövőbeli hónapokat. A program
követi ezeket a megjelenítési korlátokat; a napi bontásban a mai napot külön
napi lekérdezéssel, részleges értékként pótolja. A szervertől visszakapott időbélyegeket
az apphoz hasonlóan kezeli; az AUX v2 kérés dátumát nem tolja el UTC+8-ra.

**Üres válasz nem jelent 0 kWh fogyasztást.** A hiányzó napokat nem számolja
nullának; az összeg csak az ismert méréseket tartalmazza. Az alkalmazással való
összevetéshez a legújabb futás `summary.json` és `energy_daily.csv` fájlját használd.

Kilépési kódok: 0 = eszközlista vagy felismert adat; 2 = nincs felismert adat;
1 = hiba; 130 = megszakítás. A `--legacy-probe` a régi, általános BroadLink
riportok diagnosztikáját futtatja a korábbi `--start` / `--end` intervallummal.
Az ottani számok mértékegysége továbbra is ismeretlen lehet.

## Belépési adatok és mentések

A repository nem tartalmaz személyes jelszót, hozzáférési tokent vagy SMTP-adatot.
A belépés helyben rejtett jelszóbekéréssel vagy környezeti változókból történik;
GitHub Actionsben repository secreteket használ. Kérdés nélküli futtatáshoz
az `ACFREEDOM_USERNAME` és `ACFREEDOM_PASSWORD` változók mellett a
`--non-interactive` kapcsoló szükséges. A program nem tölti be automatikusan
az `.env` fájlokat.

A `.gitignore` kizárja a helyi `output/`, `.venv/` és `.env` fájlokat.
A mentésekben a program kitakarja a felismert hitelesítési és eszközazonosító
mezőket; megosztás előtt ellenőrizd a fájlok tartalmát. A `vendor_constants.py`
a működéshez szükséges, nyilvános protokollállandókat tartalmazza.

## A protokoll forrása és ellenőrzése

A tényleges AUX útvonal: `POST /appfront/v1/webapi/device/stats`.
A riportok: `fw_auxoverseayearconsum_v1`, `fw_auxoverseamonthconsum_v1`,
`fw_auxoverseadayconsum_v1`; paraméter: `tenelec`.
Az éves kérés szokatlan januári 00. napját is az app kódjának megfelelően küldi.
A részletes forráselemzés: [research/ENERGY_PROTOCOL.md](research/ENERGY_PROTOCOL.md).

Automatizált tesztek (szimulált és kitakart rögzített felhőválaszokkal;
valódi bejelentkezés és levélküldés nélkül):

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-email.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

A tesztek bejelentkezést, felderítést, kérésformátumot, naptári időszakokat,
adatfeldolgozást, összegzést, adatkiszűrést és hibakezelést ellenőriznek,
valamint a HTML e-mailt, a beágyazott grafikont és az SMTP TLS-kapcsolatát.
A tesztek a személyes belépési adatokat helyettesítő mintaértékeket használnak.

A bejelentkezés/inventory a [ha-aux-cloud](https://github.com/maeek/ha-aux-cloud)
MIT forrására épül, commit: `85ae111e77e92edd1b104b55a57f81ebe4c75cab`.
Az alkalmazáscsomag elemzés céljából az
[APKPure oldaláról](https://apkpure.net/ac-freedom/com.broadlink.acfreedom/download)
került letöltésre; nem kerül telepítésre vagy a ZIP-be. A Google Play csomagazonosító:
[com.broadlink.acfreedom](https://play.google.com/store/apps/details?id=com.broadlink.acfreedom).
Licenc és eredet: `THIRD_PARTY_NOTICES.md`, `LICENSE-ha-aux-cloud.txt`.
