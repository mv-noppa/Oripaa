# Oripää – julkisen taiteen wikiluettelo

Itsenäinen kopioprojekti Loimaan sovelluksesta. Lähdesivu on
[Luettelo Oripään julkisista taideteoksista ja muistomerkeistä](https://fi.wikipedia.org/wiki/Luettelo_Orip%C3%A4%C3%A4n_julkisista_taideteoksista_ja_muistomerkeist%C3%A4).
Oripäässä on oma tietokanta, aineistot ja kirjautumisistunto.

## Käyttöönotto

Aluksi: `source .venv/bin/activate` ja muista siirtyä hakemistoon Oripää.

Suorita käyttöönotto hakemistossa `/Users/mika/Documents/ChatGPT/Oripää`.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python manage.py migrate
```

Kirjaudu projektin omilla Pywikibot-istunnoilla terminaalissa. Salasanaa ei
tallenneta ohjelmakoodiin. Alla olevat komennot suoritetaan projektihakemistossa:

```bash
PYWIKIBOT_DIR="$PWD" PYWIKIBOT_NO_USER_CONFIG=2 .venv/bin/pwb login \
  -family:wikipedia -lang:fi -user:aurorakiitäjä
PYWIKIBOT_DIR="$PWD" PYWIKIBOT_NO_USER_CONFIG=2 .venv/bin/pwb login \
  -family:wikidata -lang:wikidata -user:aurorakiitäjä
.venv/bin/python manage.py import_wikilist --fetch
.venv/bin/python manage.py runserver 8000
```

Sovellus avautuu osoitteessa <http://127.0.0.1:8000/>. Ensimmäinen aineiston tuonti
edellyttää kirjautumista. Sovelluksen oma tietokanta on `db.sqlite3`.
Pywikibotin tunnus on `aurorakiitäjä` ja User-Agent `publicArtBot/1.0`.
HTTP 429 tai Wikimedia-rate-limit pysäyttää ajon.
Ensimmäinen luettelon tuonti muodostaa puuttuvan lähdeauditointitiedoston ja
tarkistaa sen ulkoisten lähdesivujen saatavuuden automaattisesti. Tämä toimii
sekä `import_wikilist --fetch`-komennolla, paikallisen JSONin tuonnissa että
sovelluksen **Päivitä Wikipediasta** -toiminnolla. Tarkistus voi pidentää tuontia.
HTTP 404 sekä tarkistamisen estymisen syyt näkyvät lähdetietojen perässä.
Lähteiden sisältö ja kattavuus tarkistetaan edelleen käsin.

Jos auditointitiedosto on jo olemassa, tuonti säilyttää sen ja sen
saatavuustiedot muuttamattomina. Puuttuva tiedosto muodostetaan myös
aiemmin tuodun luettelon seuraavalla tuonnilla. Jos alustus epäonnistuu,
tuotu luettelo säilyy tietokannassa ja käyttäjälle näytetään varoitus sekä
korjauskomennot. Yksittäisen lähdesivun yhteysvirhe tallennetaan
auditointiin tarkistuksen estymisenä.

Wikidata-tallennuksen `maxlag`-virheen jälkeen odotetaan ensin 2 sekuntia
ja seuraavan jälkeen 4 sekuntia. Konsoliin tulostetaan esimerkiksi
`hetkinen 2 sekuntia 14:05:30` (Suomen aikaa). Odotusrivejä ei näytetä
wikiluettelossa. Kolmas `maxlag`-vastaus keskeyttää tallennuksen.

## Aineistot ja Wikidata

Lukija poimii julkisen taiteen taulukon sivun johdannosta (`DEFAULT_SECTION = ""`).
JSON-viennin oletustiedosto on `oripaa_taideteokset.json`.
Valinnaiset tarkistetut aineistot ovat:

- `oripaa_taideteokset_lajityypit.json`
- `oripaa_taideteokset_tekijat_wikidata.json`
- `oripaa_taideteokset_sijainti_vuosi_tekija_lahteet.json`

Lähdeauditointi muodostetaan automaattisesti ensimmäisen tuonnin yhteydessä.
Lajityyppi- ja tekijäaineistot muodostetaan erikseen. Lähdeauditoinnin voi
muodostaa uudelleen luettelon tuonnin jälkeen komennolla
`.venv/bin/python manage.py build_source_audit`.
Tämä käsin ajettava komento korvaa nykyisen auditointitiedoston, joten säilytä
mahdolliset käsin tehdyt tarkennukset ennen sen suorittamista.
Auditoinnin lähteiden kattavuus on alustava ja tarkistetaan käsin.
Ulkoisten lähdesivujen saatavuuden voi tarkistaa komennolla
`.venv/bin/python manage.py check_source_urls`. Komento päivittää nykyisen
auditointitiedoston: HTTP-koodi, tarkistusajankohta ja saatavuustieto näkyvät
lähteen tietojen perässä tarkistusnäkymässä. Vain HTTP 404 merkitsee sivun
puuttuvaksi; muut virheet jäävät epävarmoiksi. Uudelleenohjaukset seurataan.
Tarkistus ei hyväksy eikä hylkää lähteitä automaattisesti. Auditoinnin muutos
edellyttää lähdevalintojen tarkistamista uudelleen. Jos auditointitiedosto
muodostetaan uudelleen, suorita myös saatavuustarkistus uudelleen.
Epävarmat tulokset voi tarkistaa uudelleen komennolla
`.venv/bin/python manage.py check_source_urls --only-uncertain`.
Lähteen tietojen perässä näkyy myös tarkistuksen estymisen syy, esimerkiksi
kirjautumis- tai maksuvaatimus, pääsynesto, pyyntörajoitus, DNS- tai varmennevirhe.
HTTP 403 ei yksin osoita maksullisuutta. Tarkemmat tekniset virheet säilytetään
auditointitiedostossa.
Lähteet tarkistetaan ja hyväksytään sovelluksessa ennen Wikidata-tallennusta.
Wikipediaa ei käytetä ulkopuolisena lähteenä (`P854`); tuonti-URL (`P4656`)
tallennetaan kerran hallinnollisen alueyksikön (`P131`) lähteeseen.

Hallinnollinen alueyksikkö on Oripää (`Q582140`). Luettelon tarkempi sijainti
kuuluu ominaisuuteen `P276`. Suomenkielisissä kuvauksissa käytetään muotoa
`Oripäässä`. Teoksen nimeen ei lisätä automaattista kuntatarkennetta.

## Kartat, kuvat ja muistiinpanot

Teoskohtaiset tiedostot tallennetaan hakemistoon `taideteoskuvat/<teoksen nimi>/`.
Karttapohja luodaan karttasivun ensimmäisellä avauksella. Skriptien ohjeet:

```bash
.venv/bin/python oripaa_luo_kartta_svg.py --help
.venv/bin/python oripaa_yhdista_kartta.py --help
```

## Tarkistukset

```bash
.venv/bin/python manage.py check
.venv/bin/python manage.py test
.venv/bin/python -m unittest test_wikipedia_tables_to_json.py
```

## Yksinkertainen Wikidata-sivu

Teossivun **yksinkertainen wikidata-sivu** avaa lähteettömän esikatselun
ilman lähdevalintojen tarkistusta. Luettelorivin tiedoista muodostetulle
JSONille tehdään sama dry-run kuin tavalliselle luonnokselle. Onnistuneen
dry-runin jälkeen teoshakemistoon tallennetaan erillinen
`*_ilman_lahteita_<aikaleima>.json`-varatiedosto, joka sisältää täsmälleen
lähetettävän Wikidata-payloadin. Aiemmat lähteelliset tiedostot säilyvät.
Lähteettömän esikatselun vahvistus lähettää tämän version ilman yhtään
lähdeviitettä. Esikatselu ei tee julkista tallennusta. Olemassa olevan
Q-tunnisteen tarkistus, kaksoiskappalehaku ja esikatselun allekirjoitus
ovat käytössä myös tässä vaihtoehdossa.
