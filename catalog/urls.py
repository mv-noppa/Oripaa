from django.urls import path

from . import views

urlpatterns = [
    path("", views.item_list, name="item-list"),
    path("kohde/<uuid:identifier>/", views.item_detail, name="item-detail"),
    path("kohde/<uuid:identifier>/kartta/", views.item_map, name="item-map"),
    path("kohde/<uuid:identifier>/kartta/kuva/", views.item_map_image, name="item-map-image"),
    path("kohde/<uuid:identifier>/kartta/karttakuva/", views.item_detail_map_image, name="item-detail-map-image"),
    path("kohde/<uuid:identifier>/kartta/yhdistetty/<str:image_format>/", views.item_combined_map_image, name="item-combined-map-image"),
    path(
        "kohde/<uuid:identifier>/alkuperainen-kuva/",
        views.item_original_image,
        name="item-original-image",
    ),
    path(
        "kohde/<uuid:identifier>/alkuperainen-kuva/tiedosto/",
        views.item_original_image_file,
        name="item-original-image-file",
    ),
    path(
        "kohde/<uuid:identifier>/lahteet/",
        views.source_review,
        name="source-review",
    ),
    path(
        "kohde/<uuid:identifier>/lahteet/tallenna/",
        views.source_review_save,
        name="source-review-save",
    ),
    path(
        "kohde/<uuid:identifier>/wikidata/yksinkertainen/",
        views.wikidata_simple_preview,
        name="wikidata-simple-preview",
    ),
    path(
        "kohde/<uuid:identifier>/wikidata/esikatselu/",
        views.wikidata_preview,
        name="wikidata-preview",
    ),
    path(
        "kohde/<uuid:identifier>/wikidata/sivuntekopolku/",
        views.wikidata_creation_path,
        name="wikidata-creation-path",
    ),
    path(
        "kohde/<uuid:identifier>/wikidata/tallenna/",
        views.wikidata_create,
        name="wikidata-create",
    ),
    path(
        "kohde/<uuid:identifier>/wikidata/quickstatements/",
        views.wikidata_quickstatements,
        name="wikidata-quickstatements",
    ),
    path(
        "kohde/<uuid:identifier>/wikidata/quickstatements/avaa/",
        views.wikidata_quickstatements_start,
        name="wikidata-quickstatements-start",
    ),
    path(
        "kohde/<uuid:identifier>/wikidata/quickstatements/ohita/",
        views.wikidata_quickstatements_decline,
        name="wikidata-quickstatements-decline",
    ),
    path(
        "kohde/<uuid:identifier>/wikidata/quickstatements/tarkista/",
        views.wikidata_quickstatements_verify,
        name="wikidata-quickstatements-verify",
    ),
    path(
        "kohde/<uuid:identifier>/wikidata/quickstatements/epaonnistui/",
        views.wikidata_quickstatements_not_done,
        name="wikidata-quickstatements-not-done",
    ),
    path("kohde/<int:pk>/", views.item_detail_legacy, name="item-detail-legacy"),
    path("api/pywikibot-status/", views.login_status, name="login-status"),
    path("paivita/", views.refresh_list, name="refresh-list"),
    path(
        "wikipedia/wikidata-tunnisteet/esikatselu/",
        views.wikipedia_qid_preview,
        name="wikipedia-qid-preview",
    ),
    path(
        "wikipedia/wikidata-tunnisteet/paivita/",
        views.wikipedia_qid_refresh,
        name="wikipedia-qid-refresh",
    ),
    path(
        "wikipedia/wikidata-tunnisteet/kohde/<uuid:identifier>/rajaus/",
        views.wikipedia_qid_exclusion,
        name="wikipedia-qid-exclusion",
    ),
    path(
        "wikipedia/wikidata-tunnisteet/tallenna/",
        views.wikipedia_qid_save,
        name="wikipedia-qid-save",
    ),
]
