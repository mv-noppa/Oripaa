import json
import logging
from datetime import timedelta
from urllib.parse import urlencode
from uuid import uuid4

from django.contrib import messages
from django.core.paginator import Paginator
from django.db import OperationalError
from django.db.models import Q
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST
from django.utils import timezone
from pywikibot.exceptions import Error as PywikibotError
from requests.exceptions import RequestException

from wikipedia_tables_to_json import (
    BOT_USERNAME,
    LoginRequiredError,
    WikimediaRateLimitError,
    configure_pywikibot,
)

from .artwork_images import (
    ArtworkImageError,
    download_original_artwork_image,
    stored_artwork_image,
)
from .artwork_text_exports import ArtworkTextExportError, save_dry_run_text, save_simple_draft_json
from .artwork_maps import ensure_artwork_map, artwork_detail_map_path, artwork_combined_map_path
from .models import WikiItem, WikiList
from .quickstatements import (
    QuickStatementsError,
    build_quickstatements_commands,
    entity_matches_payload,
    find_recent_quickstatements_item,
    quickstatements_prefill_url,
    recent_created_entities,
)
from .services import fetch_and_import, fetch_wikidata_data, pywikibot_login_status
from .source_review import (
    SourceReviewError,
    approved_sources_by_field,
    save_source_review,
    source_review_state,
)
from .wikidata_creation import (
    WikidataCreationError,
    build_wikidata_draft,
    build_simple_wikidata_draft,
    create_wikidata_item,
    find_duplicate_candidates,
    item_existing_qid,
    list_finnish_description,
    sign_draft,
    validate_and_simulate,
    verify_draft_signature,
)
from .wikipedia_wikidata_updates import (
    WikipediaUpdateError,
    build_wikipedia_update_preview,
    excluded_wikipedia_items,
    fetch_and_synchronize_wikipedia_qids,
    pending_wikipedia_items,
    save_wikipedia_update,
)

ITEM_LIST_RETURN_SESSION_KEY = "catalog_item_list_return_url"
QUICKSTATEMENTS_SESSION_KEY = "catalog_quickstatements_fallbacks"
STATEMENT_PREVIEWS_SESSION_KEY = "catalog_statement_previews"
wikidata_logger = logging.getLogger("catalog.wikidata")


def _quickstatements_fallback(request, identifier):
    fallbacks = request.session.get(QUICKSTATEMENTS_SESSION_KEY, {})
    return fallbacks.get(str(identifier)) if isinstance(fallbacks, dict) else None


def _save_quickstatements_fallback(request, item, payload, error="", preview_id=""):
    commands = build_quickstatements_commands(payload)
    fallbacks = request.session.get(QUICKSTATEMENTS_SESSION_KEY, {})
    if not isinstance(fallbacks, dict):
        fallbacks = {}
    fallback = {
        "commands": commands,
        "url": quickstatements_prefill_url(commands),
        "expected_payload": payload,
        "started_at": timezone.now().isoformat(),
        "last_error": str(error),
        "preview_id": preview_id,
    }
    fallbacks[str(item.local_identifier)] = fallback
    request.session[QUICKSTATEMENTS_SESSION_KEY] = fallbacks
    return fallback


def _clear_quickstatements_fallback(request, identifier):
    fallbacks = request.session.get(QUICKSTATEMENTS_SESSION_KEY, {})
    if isinstance(fallbacks, dict) and str(identifier) in fallbacks:
        del fallbacks[str(identifier)]
        request.session[QUICKSTATEMENTS_SESSION_KEY] = fallbacks


def _remembered_item_list_url(request):
    url = request.session.get(ITEM_LIST_RETURN_SESSION_KEY, "/")
    return url if isinstance(url, str) and url.startswith("/") and not url.startswith("//") else "/"


def item_list(request):
    # Keep pagination, search, and area filters while the user visits details,
    # reviews sources, and creates a Wikidata item.
    request.session[ITEM_LIST_RETURN_SESSION_KEY] = request.get_full_path()
    wiki_list = WikiList.objects.first()
    items = WikiItem.objects.none()
    areas = []
    query = request.GET.get("q", "").strip()
    selected_area = request.GET.get("alue", "").strip()
    if wiki_list:
        items = wiki_list.items.all()
        areas = list(items.exclude(area="").order_by("area").values_list("area", flat=True).distinct())
        if query:
            items = items.filter(
                Q(name__icontains=query)
                | Q(place__icontains=query)
                | Q(area__icontains=query)
                | Q(artist__icontains=query)
                | Q(year__icontains=query)
            )
        if selected_area:
            items = items.filter(area=selected_area)
    page = Paginator(items, 24).get_page(request.GET.get("sivu"))
    return render(
        request,
        "catalog/item_list.html",
        {
            "wiki_list": wiki_list,
            "page": page,
            "areas": areas,
            "query": query,
            "selected_area": selected_area,
            "pending_wikipedia_qids": (
                pending_wikipedia_items(wiki_list) if wiki_list else []
            ),
            "excluded_wikipedia_qids": (
                excluded_wikipedia_items(wiki_list) if wiki_list else []
            ),
        },
    )


def _render_item_detail(request, item):
    fields = [
        (key, value)
        for key, value in item.raw_data.items()
        if not key.startswith("_") and value
    ]
    review = None
    review_error = ""
    if not item_existing_qid(item):
        try:
            review = source_review_state(item)
        except SourceReviewError as error:
            review_error = str(error)
    return render(
        request,
        "catalog/item_detail.html",
        {
            "item": item,
            "fields": fields,
            "map_page_qid": item.wikidata_qid or item_existing_qid(item),
            "source_review": review,
            "source_review_error": review_error,
            "item_list_return_url": _remembered_item_list_url(request),
            "original_image_url": (
                reverse("item-original-image-file", args=[item.local_identifier])
                if stored_artwork_image(item)
                else ""
            ),
        },
    )


def item_detail(request, identifier):
    return _render_item_detail(
        request, get_object_or_404(WikiItem, local_identifier=identifier)
    )


def item_map(request, identifier):
    item = get_object_or_404(WikiItem, local_identifier=identifier)
    ensure_artwork_map(item)
    return render(request, "catalog/item_map.html", {
        "item": item,
        "has_detail_map": artwork_detail_map_path(item).is_file(),
        "has_combined_svg": artwork_combined_map_path(item).is_file(),
        "has_combined_png": artwork_combined_map_path(item, "png").is_file(),
    })


def item_map_image(request, identifier):
    item = get_object_or_404(WikiItem, local_identifier=identifier)
    path = ensure_artwork_map(item)
    response = FileResponse(path.open("rb"), content_type="image/svg+xml", filename=path.name)
    response["Cache-Control"] = "no-cache"
    return response


def item_detail_map_image(request, identifier):
    item = get_object_or_404(WikiItem, local_identifier=identifier)
    path = artwork_detail_map_path(item)
    if not path.is_file():
        raise Http404("Karttakuvaa ei ole tallennettu.")
    response = FileResponse(path.open("rb"), content_type="image/svg+xml", filename=path.name)
    response["Cache-Control"] = "no-cache"
    return response


def item_combined_map_image(request, identifier, image_format):
    item = get_object_or_404(WikiItem, local_identifier=identifier)
    if image_format not in {"svg", "png"}:
        raise Http404("Tuntematon karttakuvan muoto.")
    path = artwork_combined_map_path(item, image_format)
    if not path.is_file():
        raise Http404("Yhdistettyä karttakuvaa ei ole tallennettu.")
    content_type = "image/svg+xml" if image_format == "svg" else "image/png"
    response = FileResponse(path.open("rb"), content_type=content_type, filename=path.name)
    response["Cache-Control"] = "no-cache"
    return response


def item_detail_legacy(request, pk):
    """Keep old local bookmarks working after switching detail URLs to UUIDs."""
    wiki_list = WikiList.objects.first()
    return _render_item_detail(
        request, get_object_or_404(WikiItem, wiki_list=wiki_list, source_index=pk)
    )


@require_POST
def item_original_image(request, identifier):
    item = get_object_or_404(WikiItem, local_identifier=identifier)
    try:
        download_original_artwork_image(item)
    except ArtworkImageError as error:
        logging.getLogger("catalog.images").warning(
            "Sopivaa alkuperäistä teoskuvaa ei löytynyt: local_identifier=%s error=%s",
            identifier,
            error,
        )
        messages.info(request, "Ei sopivaa teoskuvaa.")
    else:
        messages.success(request, "Alkuperäinen teoskuva tallennettiin ja näytetään sivulla.")
    return redirect("item-detail", identifier=identifier)


def item_original_image_file(request, identifier):
    item = get_object_or_404(WikiItem, local_identifier=identifier)
    path = stored_artwork_image(item)
    if not path:
        raise Http404("Teoskuvaa ei ole tallennettu.")
    content_type = "image/png" if path.suffix.casefold() == ".png" else "image/jpeg"
    return FileResponse(path.open("rb"), content_type=content_type, filename=path.name)


def source_review(request, identifier):
    item = get_object_or_404(WikiItem, local_identifier=identifier)
    if item_existing_qid(item):
        messages.info(request, "Kohteella on jo Wikidata-tunniste, joten lähteitä ei tarvitse tarkistaa luontia varten.")
        return redirect("item-detail", identifier=item.local_identifier)
    try:
        review = source_review_state(item)
    except SourceReviewError as error:
        messages.error(request, f"Lähteiden tarkistus ei onnistu: {error}")
        return redirect("item-detail", identifier=item.local_identifier)
    return render(
        request,
        "catalog/source_review.html",
        {"item": item, "review": review},
    )


@require_POST
def source_review_save(request, identifier):
    item = get_object_or_404(WikiItem, local_identifier=identifier)
    if item_existing_qid(item):
        messages.info(request, "Kohteella on jo Wikidata-tunniste, joten luonti ohitettiin.")
        return redirect("item-detail", identifier=item.local_identifier)
    submitted = {
        key.removeprefix("source_"): value
        for key, value in request.POST.items()
        if key.startswith("source_")
    }
    try:
        save_source_review(item, submitted)
    except (SourceReviewError, OperationalError) as error:
        messages.error(request, f"Lähteiden tarkistus epäonnistui: {error}")
        return redirect("source-review", identifier=item.local_identifier)
    messages.success(request, "Lähdevalinnat tallennettiin. Vain hyväksyttyjä lähteitä käytetään Wikidata-esikatselussa.")
    return redirect("wikidata-preview", identifier=item.local_identifier)


def wikidata_simple_preview(request, identifier):
    return wikidata_preview(request, identifier, without_references=True)


def wikidata_preview(request, identifier, without_references=False):
    import pywikibot

    item = get_object_or_404(WikiItem, local_identifier=identifier)
    if item_existing_qid(item):
        messages.info(request, "Kohteella on jo Wikidata-tunniste, joten luonti ohitettiin.")
        return redirect("item-detail", identifier=item.local_identifier)
    if not without_references:
        try:
            approved_sources = approved_sources_by_field(item)
        except SourceReviewError as error:
            messages.info(request, f"Tarkista lähteet ennen Wikidata-esikatselua: {error}")
            return redirect("source-review", identifier=item.local_identifier)
    try:
        configure_pywikibot()
        repo = pywikibot.Site("wikidata", "wikidata")
        draft = (
            build_simple_wikidata_draft(item, repo) if without_references
            else build_wikidata_draft(item, repo, approved_sources)
        )
        validation = validate_and_simulate(draft, repo)
        duplicates = find_duplicate_candidates(repo, [item.name, draft["label"]])
        confirmation_token = sign_draft(item, draft)
    except (
        WikidataCreationError,
        WikimediaRateLimitError,
        PywikibotError,
        RequestException,
        OSError,
        ValueError,
    ) as error:
        messages.error(request, f"Wikidata-esikatselu epäonnistui: {error}")
        return redirect("item-detail", identifier=item.local_identifier)
    backup_export = None
    if without_references:
        try:
            backup_export = save_simple_draft_json(item, draft)
        except ArtworkTextExportError as error:
            messages.error(request, str(error))
            return redirect("item-detail", identifier=item.local_identifier)
    try:
        text_export = save_dry_run_text(item, draft)
    except ArtworkTextExportError as error:
        logging.getLogger("catalog.images").warning(
            "Dry-run-tekstitallennus epäonnistui: local_identifier=%s error=%s",
            identifier,
            error,
        )
        messages.warning(request, str(error))
        text_export = None
    preview_id = uuid4().hex
    previews = request.session.get(STATEMENT_PREVIEWS_SESSION_KEY, {})
    previews[preview_id] = {
        "item": str(item.local_identifier),
        "statements": draft.get("statements", []),
        "payload": draft["payload"],
    }
    request.session[STATEMENT_PREVIEWS_SESSION_KEY] = dict(list(previews.items())[-12:])
    quickstatements_error = ""
    try:
        build_quickstatements_commands(draft["payload"])
    except QuickStatementsError as error:
        quickstatements_error = str(error)
    return render(
        request,
        "catalog/wikidata_preview.html",
        {
            "item": item,
            "draft": draft,
            "validation": validation,
            "duplicates": duplicates,
            "confirmation_token": confirmation_token,
            "text_export": text_export,
            "without_references": without_references,
            "backup_export": backup_export,
            "preview_id": preview_id,
            "quickstatements_error": quickstatements_error,
        },
    )


def wikidata_creation_path(request, identifier):
    item = get_object_or_404(WikiItem, local_identifier=identifier)
    preview_id = request.GET.get("esikatselu", "")
    previews = request.session.get(STATEMENT_PREVIEWS_SESSION_KEY, {})
    preview = previews.get(preview_id, {})
    if preview.get("item") != str(item.local_identifier):
        preview = {}
        preview_id = ""
    description = request.GET.get("kuvaus", "").strip() or list_finnish_description(item)
    qid = item_existing_qid(item)
    manually_created = False
    if request.GET.get("tarkista") == "1" and not qid:
        qid = _check_manually_created_item(request, item, description)
        manually_created = bool(qid)
    new_item_url = ""
    if not qid:
        query = urlencode({
            "title": "Special:NewItem",
            "uselang": "fi",
            "language": "fi",
            "label": item.name.strip(),
            "description": description,
        })
        new_item_url = f"https://www.wikidata.org/w/index.php?{query}"
    return render(request, "catalog/wikidata_creation_path.html", {
        "item": item,
        "description": description,
        "new_item_url": new_item_url,
        "qid": qid,
        "manually_created": manually_created,
        "preview_id": preview_id,
        "statements": preview.get("statements"),
    })


def _check_manually_created_item(request, item, description):
    import pywikibot

    expected = {
        "labels": {"fi": {"value": item.name.strip()}},
        "descriptions": {"fi": {"value": description}},
    }
    try:
        configure_pywikibot()
        repo = pywikibot.Site("wikidata", "wikidata")
        entities = recent_created_entities(repo, BOT_USERNAME, timezone.now() - timedelta(days=7))
    except (WikimediaRateLimitError, PywikibotError, RequestException, OSError, ValueError) as error:
        messages.error(request, f"Wikidata-tarkistus epäonnistui: {error}")
        return ""
    matches = [qid for qid, entity in entities.items() if entity_matches_payload(entity, expected)]
    if len(matches) == 1:
        return matches[0]
    if matches:
        messages.warning(request, "Äskettäin luoduista kohteista löytyi useita samalla nimellä ja kuvauksella.")
    else:
        messages.info(request, "Äskettäin luoduista kohteista ei löytynyt samaa suomenkielistä nimeä ja kuvausta. Jos loit kohteen juuri, yritä hetken kuluttua uudelleen.")
    return ""


@require_POST
def wikidata_create(request, identifier):
    import pywikibot

    item = None
    draft = None
    write_attempted = False
    wikidata_logger.debug(
        "Wikidata-tallennusyritys aloitettu: local_identifier=%s path=%s",
        identifier,
        request.path,
    )
    try:
        # Do not hold a SQLite transaction during Wikidata/Wikipedia network
        # calls. A long read transaction in DELETE journal mode used to block
        # source-review writes made in another browser tab.
        item = get_object_or_404(WikiItem, local_identifier=identifier)
        wikidata_logger.debug(
            "Kohde ladattu: local_identifier=%s source_index=%s name=%r",
            item.local_identifier,
            item.source_index,
            item.name,
        )
        if item_existing_qid(item):
            wikidata_logger.warning(
                "Tallennus ohitettiin, koska kohteella on jo Q-tunnus: local_identifier=%s",
                item.local_identifier,
            )
            messages.info(request, "Kohteella on jo Wikidata-tunniste, joten luonti ohitettiin.")
            return redirect("item-detail", identifier=item.local_identifier)
        without_references = request.POST.get("without_references") == "1"
        approved_sources = {} if without_references else approved_sources_by_field(item)
        wikidata_logger.debug(
            "Hyväksytyt lähteet kentittäin: %s",
            json.dumps(
                {key: len(value) for key, value in approved_sources.items()},
                ensure_ascii=False,
                sort_keys=True,
            ),
        )
        configure_pywikibot()
        repo = pywikibot.Site("wikidata", "wikidata")
        wikidata_logger.debug("Pywikibotin Wikidata-sivusto alustettu: %s", repo)
        draft = (
            build_simple_wikidata_draft(item, repo) if without_references
            else build_wikidata_draft(item, repo, approved_sources)
        )
        wikidata_logger.debug(
            "Wikidata-luonnos rakennettu: summary=%r\npayload=%s",
            draft.get("summary", ""),
            draft.get("payload_json")
            or json.dumps(
                draft.get("payload", {}),
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            ),
        )
        verify_draft_signature(item, draft, request.POST.get("confirmation_token", ""))
        wikidata_logger.debug(
            "Esikatselun allekirjoitus tarkistettu: local_identifier=%s",
            item.local_identifier,
        )
        write_attempted = True
        qid = create_wikidata_item(item, draft, repo)
    except (
        WikidataCreationError,
        WikimediaRateLimitError,
        PywikibotError,
        RequestException,
        OSError,
        ValueError,
        SourceReviewError,
        OperationalError,
    ) as error:
        wikidata_logger.exception(
            "Wikidata-tallennus epäonnistui: local_identifier=%s error_type=%s error=%s",
            identifier,
            type(error).__name__,
            error,
        )
        if write_attempted and item is not None and draft is not None:
            item.wikidata_creation_failure_count += 1
            item.save(update_fields=["wikidata_creation_failure_count"])
            wikidata_logger.warning(
                "Wikidata-tallennuksen epäonnistumislaskuri: local_identifier=%s count=%s",
                item.local_identifier,
                item.wikidata_creation_failure_count,
            )
            if item.wikidata_creation_failure_count >= 1:
                try:
                    _save_quickstatements_fallback(request, item, draft["payload"], error)
                except QuickStatementsError as quickstatements_error:
                    wikidata_logger.exception(
                        "QuickStatements-komentojen muodostaminen epäonnistui: %s",
                        quickstatements_error,
                    )
                else:
                    messages.error(
                        request,
                        f"Wikidata-tallennus epäonnistui: {error}",
                    )
                    return redirect(
                        "wikidata-quickstatements",
                        identifier=item.local_identifier,
                    )
        messages.error(request, f"Wikidata-tallennus epäonnistui: {error}")
        return redirect("item-detail", identifier=identifier)
    wikidata_logger.info(
        "Wikidata-tallennus onnistui: local_identifier=%s qid=%s",
        identifier,
        qid,
    )
    messages.success(
        request,
        f"Kohde tallennettiin Wikidataan yhdellä muokkauksella: {qid}.",
        extra_tags="map-link",
    )
    return redirect("item-detail", identifier=identifier)


@require_POST
def wikidata_quickstatements_start(request, identifier):
    item = get_object_or_404(WikiItem, local_identifier=identifier)
    if item_existing_qid(item):
        messages.info(request, "Kohteella on jo Wikidata-tunniste.")
        return redirect("item-detail", identifier=identifier)
    preview_id = request.POST.get("preview_id", "")
    previews = request.session.get(STATEMENT_PREVIEWS_SESSION_KEY, {})
    preview = previews.get(preview_id, {})
    if preview.get("item") != str(identifier) or "payload" not in preview:
        messages.error(request, "QuickStatements-esikatselu on vanhentunut. Tee uusi Dry-run.")
        return redirect("item-detail", identifier=identifier)
    fallback = _quickstatements_fallback(request, identifier)
    if not fallback or fallback.get("preview_id") != preview_id:
        try:
            fallback = _save_quickstatements_fallback(
                request, item, preview["payload"], preview_id=preview_id
            )
        except QuickStatementsError as error:
            messages.error(request, str(error))
            return redirect("item-detail", identifier=identifier)
    return redirect(fallback["url"])


def wikidata_quickstatements(request, identifier):
    item = get_object_or_404(WikiItem, local_identifier=identifier)
    fallback = _quickstatements_fallback(request, identifier)
    if item_existing_qid(item):
        _clear_quickstatements_fallback(request, identifier)
        messages.info(request, "Kohteella on jo Wikidata-tunniste.")
        return redirect("item-detail", identifier=identifier)
    if not fallback:
        messages.info(
            request,
            "QuickStatements-varatallennus tulee tarjolle ensimmäisen epäonnistuneen tallennusyrityksen jälkeen.",
        )
        return redirect("item-detail", identifier=identifier)
    return render(
        request,
        "catalog/wikidata_quickstatements.html",
        {"item": item, "fallback": fallback},
    )


@require_POST
def wikidata_quickstatements_decline(request, identifier):
    item = get_object_or_404(WikiItem, local_identifier=identifier)
    item.wikidata_creation_failure_count = 0
    item.save(update_fields=["wikidata_creation_failure_count"])
    _clear_quickstatements_fallback(request, identifier)
    messages.info(request, "QuickStatements-varatallennus ohitettiin.")
    return redirect("item-detail", identifier=identifier)


@require_POST
def wikidata_quickstatements_not_done(request, identifier):
    item = get_object_or_404(WikiItem, local_identifier=identifier)
    fallback = _quickstatements_fallback(request, identifier)
    preview_id = request.POST.get("preview_id")
    if not fallback or (preview_id and fallback.get("preview_id") != preview_id):
        messages.error(request, "QuickStatements-varatallennuksen tiedot ovat vanhentuneet.")
        return redirect("item-detail", identifier=identifier)
    messages.info(
        request,
        "Kohdetta ei merkitty tehdyksi. Voit avata samat QuickStatements-komennot uudelleen.",
    )
    return redirect("wikidata-quickstatements", identifier=item.local_identifier)


@require_POST
def wikidata_quickstatements_verify(request, identifier):
    import pywikibot

    item = get_object_or_404(WikiItem, local_identifier=identifier)
    if item_existing_qid(item):
        _clear_quickstatements_fallback(request, identifier)
        messages.info(request, "Kohteella on jo Wikidata-tunniste.")
        return redirect("item-detail", identifier=identifier)
    fallback = _quickstatements_fallback(request, identifier)
    preview_id = request.POST.get("preview_id")
    if not fallback or (preview_id and fallback.get("preview_id") != preview_id):
        messages.error(request, "QuickStatements-tarkistuksen tiedot ovat vanhentuneet.")
        return redirect("item-detail", identifier=identifier)
    try:
        configure_pywikibot()
        repo = pywikibot.Site("wikidata", "wikidata")
        qid, entity = find_recent_quickstatements_item(
            repo,
            BOT_USERNAME,
            fallback["started_at"],
            fallback["expected_payload"],
        )
    except (
        QuickStatementsError,
        WikimediaRateLimitError,
        PywikibotError,
        RequestException,
        OSError,
        ValueError,
    ) as error:
        wikidata_logger.exception(
            "QuickStatements-tuloksen API-tarkistus epäonnistui: local_identifier=%s error=%s",
            identifier,
            error,
        )
        messages.error(request, f"QuickStatements-tulosta ei voitu vahvistaa: {error}")
        return redirect("wikidata-quickstatements", identifier=identifier)

    item.wikidata_url = f"https://www.wikidata.org/wiki/{qid}"
    try:
        item.wikidata_data = fetch_wikidata_data([qid]).get(qid, {})
    except (
        WikimediaRateLimitError,
        PywikibotError,
        RequestException,
        OSError,
        ValueError,
    ) as error:
        wikidata_logger.warning(
            "Varmennetun QuickStatements-kohteen näyttötietojen haku epäonnistui: qid=%s error=%s",
            qid,
            error,
        )
        item.wikidata_data = {
            "id": qid,
            "label": entity.get("labels", {}).get("fi", {}).get("value", item.name),
            "description": entity.get("descriptions", {}).get("fi", {}).get("value", ""),
            "url": item.wikidata_url,
            "properties": [],
        }
    item.wikidata_created_locally = True
    item.wikidata_creation_failure_count = 0
    item.save(
        update_fields=[
            "wikidata_url",
            "wikidata_data",
            "wikidata_created_locally",
            "wikidata_creation_failure_count",
        ]
    )
    _clear_quickstatements_fallback(request, identifier)
    wikidata_logger.info(
        "QuickStatements-kohde varmennettiin käyttäjän tuoreista muokkauksista: local_identifier=%s qid=%s",
        identifier,
        qid,
    )
    messages.success(
        request,
        f"QuickStatementsilla luotu kohde varmennettiin Wikimedian API:sta: {qid}.",
    )
    return redirect("item-detail", identifier=identifier)


def wikipedia_qid_preview(request):
    wiki_list = get_object_or_404(WikiList, pk=request.GET.get("luettelo"))
    try:
        preview = build_wikipedia_update_preview(wiki_list)
    except (
        WikipediaUpdateError,
        WikimediaRateLimitError,
        PywikibotError,
        RequestException,
        OSError,
        ValueError,
    ) as error:
        if "ei ole lisättäviä Q-tunnisteita" in str(error):
            messages.success(
                request,
                "Wikipedia-tunnisteet päivitettiin. Luettelosta ei enää puutu paikallisesti luotuja Q-tunnisteita.",
            )
        else:
            messages.error(request, f"Wikipedia-diffin muodostaminen epäonnistui: {error}")
        return redirect(_remembered_item_list_url(request))
    return render(
        request,
        "catalog/wikipedia_qid_preview.html",
        {
            "wiki_list": wiki_list,
            "preview": preview,
            "item_list_return_url": _remembered_item_list_url(request),
        },
    )


@require_POST
def wikipedia_qid_refresh(request):
    wiki_list = get_object_or_404(WikiList, pk=request.POST.get("luettelo"))
    try:
        pending, updated = fetch_and_synchronize_wikipedia_qids(wiki_list)
    except (
        WikipediaUpdateError,
        WikimediaRateLimitError,
        PywikibotError,
        RequestException,
        OSError,
        ValueError,
    ) as error:
        messages.error(request, f"Wikipedia-tunnisteiden päivitys epäonnistui: {error}")
    else:
        messages.success(
            request,
            f"Wikipedia-tunnisteet päivitettiin: {updated} käsin lisättyä tunnistetta löydettiin, "
            f"{len(pending)} puuttuu edelleen.",
        )
    return redirect(_remembered_item_list_url(request))


@require_POST
def wikipedia_qid_exclusion(request, identifier):
    item = get_object_or_404(WikiItem, local_identifier=identifier)
    mode = request.POST.get("mode")
    if mode not in {"exclude", "include"}:
        messages.error(request, "Tuntematon Wikipedia-diffin listatoiminto.")
        return redirect(_remembered_item_list_url(request))
    item.wikipedia_update_excluded = mode == "exclude"
    item.save(update_fields=["wikipedia_update_excluded"])
    if item.wikipedia_update_excluded:
        messages.success(
            request,
            f"{item.name} ohitetaan seuraavissa Wikipedia-diffeissä.",
        )
    else:
        messages.success(
            request,
            f"{item.name} palautettiin Wikipedia-diffin tarkistuslistaan.",
        )
    return redirect(_remembered_item_list_url(request))


@require_POST
def wikipedia_qid_save(request):
    wiki_list = get_object_or_404(WikiList, pk=request.POST.get("luettelo"))
    try:
        changes = save_wikipedia_update(
            wiki_list, request.POST.get("confirmation_token", "")
        )
    except (
        WikipediaUpdateError,
        WikimediaRateLimitError,
        PywikibotError,
        RequestException,
        OSError,
        ValueError,
    ) as error:
        messages.error(request, f"Wikipedia-tallennus epäonnistui: {error}")
    else:
        messages.success(
            request,
            f"Wikipedia-luetteloon lisättiin {len(changes)} Wikidata-tunnistetta yhdellä muokkauksella.",
        )
    return redirect(_remembered_item_list_url(request))


def login_status(request):
    return JsonResponse(pywikibot_login_status())


@require_POST
def refresh_list(request):
    status = pywikibot_login_status()
    if not status["ok"]:
        messages.error(
            request,
            "Pywikibot-kirjautuminen ei ole voimassa. Suorita ensin: pywikibot-login",
        )
        return redirect(_remembered_item_list_url(request))
    current = WikiList.objects.first()
    try:
        if current:
            wiki_list = fetch_and_import(url=current.source_url, section=current.section)
        else:
            wiki_list = fetch_and_import()
    except (LoginRequiredError, ValueError, OSError) as error:
        messages.error(request, f"Päivitys epäonnistui: {error}")
    else:
        messages.success(request, "Wikiluettelo päivitettiin paikalliseen tietokantaan.")
        if warning := getattr(wiki_list, "source_audit_warning", ""):
            messages.warning(request, warning)
    return redirect(_remembered_item_list_url(request))
