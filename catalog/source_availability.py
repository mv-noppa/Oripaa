from datetime import datetime, timezone
import socket
import ssl
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener


class _RedirectHandler(HTTPRedirectHandler):
    def http_error_308(self, request, response, code, message, headers):
        # Python 3.9 does not yet handle permanent redirects. For GET, 308
        # has the same request-preserving semantics as 307.
        return self.http_error_302(request, response, 307, message, headers)


def urlopen(request, timeout):
    return build_opener(_RedirectHandler()).open(request, timeout=timeout)


def _connection_failure(error):
    reason = error.reason if isinstance(error, URLError) else error
    if isinstance(reason, ssl.SSLCertVerificationError):
        return "varmennevirhe", "Sivun TLS-varmennetta ei voitu vahvistaa; suojattu yhteys estyi."
    if isinstance(reason, ssl.SSLError):
        return "tls_virhe", "Suojatun TLS-yhteyden muodostaminen epäonnistui."
    if isinstance(reason, socket.gaierror):
        return "nimipalveluvirhe", "Verkkotunnuksen osoitetta ei saatu nimipalvelusta (DNS)."
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return "aikakatkaisu", "Sivu ei vastannut määräajassa (aikakatkaisu)."
    if isinstance(reason, ConnectionRefusedError):
        return "yhteys_torjuttu", "Palvelin torjui verkkoyhteyden."
    return "yhteysvirhe", "Verkkoyhteys epäonnistui; tarkempi virhe on tallennettu auditointitiedostoon."


def check_source_url(url, timeout=10):
    """Check with GET (also follows redirects); never infer 404 from network errors."""
    result = {"tarkistettu": datetime.now(timezone.utc).isoformat()}
    encoded_url = quote(url, safe=":/?#[]@!$&'()*+,;=%")
    request = Request(encoded_url, headers={"User-Agent": "publicArtBot/1.0 (Oripää source audit)"})
    try:
        with urlopen(request, timeout=timeout) as response:
            code = response.status
            result["lopullinen_url"] = response.geturl()
    except HTTPError as error:
        code = error.code
        result["lopullinen_url"] = error.geturl()
        error.close()
    except (URLError, OSError, ValueError) as error:
        reason, message = _connection_failure(error)
        return {
            **result,
            "http_koodi": None,
            "tila": "tarkistus_epäonnistui",
            "eston_syy": reason,
            "huomio": "Tarkistaminen estyi: " + message,
            "virhe": str(error),
        }
    result["http_koodi"] = code
    if code == 404:
        result.update(tila="puuttuu", huomio="Lähdesivua ei löytynyt (HTTP 404).")
    elif (urlparse(result.get("lopullinen_url", "")).hostname or "").lower() in {"sedo.com", "www.sedo.com"}:
        result.update(
            tila="epävarma", eston_syy="verkkotunnus_myynnissä",
            huomio="Tarkistaminen estyi: lähdeosoite ohjautuu verkkotunnusten myyntipalveluun (Sedo). Alkuperäistä lähdesivua ei voitu tarkistaa.",
        )
    elif 200 <= code < 300:
        result.update(tila="saatavilla", huomio=f"Lähdesivu vastasi (HTTP {code}).")
    else:
        reasons = {
            401: ("kirjautuminen", "Palvelin vaatii kirjautumisen (HTTP 401)."),
            402: ("maksu_vaaditaan", "Palvelin vaatii maksun (HTTP 402)."),
            403: ("pääsy_estetty", "Palvelin esti pääsyn (HTTP 403). Vastauksesta ei voi päätellä, onko sisältö maksullinen vai estetäänkö automaattinen tarkistus."),
            429: ("pyyntörajoitus", "Palvelin rajoitti pyyntöjä (HTTP 429). Tarkista myöhemmin uudelleen."),
            451: ("oikeudellinen_rajoitus", "Pääsy on estetty oikeudellisesta syystä (HTTP 451)."),
        }
        reason, message = reasons.get(code, (
            "palvelinvirhe" if code >= 500 else "http_virhe",
            f"Palvelin palautti virheen (HTTP {code})." if code >= 500 else f"Sivun saatavuus jäi epävarmaksi (HTTP {code}).",
        ))
        result.update(
            tila="epävarma",
            eston_syy=reason,
            huomio="Tarkistaminen estyi: " + message,
        )
    return result
