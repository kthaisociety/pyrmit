"""Crawler helpers: robots.txt wildcards, URL keys, off-topic PDFs, tolerant sitemaps."""

import asyncio
import gzip
import json
from argparse import Namespace

import httpx
import pytest

from corpus import crawl
from corpus.crawl import (
    _SITE_INDEX,
    KEEP_SCORE,
    content_relevance,
    fold,
    is_banner_text,
    link_relevance,
    main_text,
    off_topic_pdf,
    parse_sitemap,
    robots_parser,
    url_key,
)

AGENT = "PyrmitCorpusBuilder/0.1"


def test_robots_wildcards():
    parser = robots_parser("User-agent: *\nDisallow: /*.html.printable\nDisallow: /*?sv.state=*\nDisallow: /bd$\n"
                           "Allow: /x/y\nDisallow: /x\n")
    assert parser.can_fetch(AGENT, "https://a.se/bygga/bygglov.html")
    assert not parser.can_fetch(AGENT, "https://a.se/bygga/bygglov.html.printable")
    assert not parser.can_fetch(AGENT, "https://a.se/sida?sv.state=1")
    assert not parser.can_fetch(AGENT, "https://a.se/bd") and parser.can_fetch(AGENT, "https://a.se/bdx")
    assert parser.can_fetch(AGENT, "https://a.se/x/y") and not parser.can_fetch(AGENT, "https://a.se/x/z")


def test_url_key_merges_scheme_and_www():
    assert url_key("http://www.essunga.se/download/a.pdf") == url_key("https://essunga.se/download/a.pdf#page=2")
    assert url_key("https://a.se/p?id=1") != url_key("https://a.se/p?id=2")
    page = "https://heby.se/detaljplaner/dp-405"
    assert url_key(page + "?open.12_4c7cc5c917a1d92c1eafbc=true") == url_key(page) == url_key(page + ".printable")
    assert url_key(page + "?sv.url=12.4a4c43&state=showSendMessage") == url_key(page)


def test_off_topic_pdf():
    assert off_topic_pdf("Årsredovisning 2024")
    assert off_topic_pdf("https://x.se/Anm%C3%A4lan%20om%20hygienisk%20verksamhet.pdf")
    assert not off_topic_pdf("Detaljplan för vårdboende (hemtjanst)")
    # Only the obvious: meeting packs, waste and budgets may hold planning facts (left to corpus.pdf_filter)
    assert not off_topic_pdf("Kallelse MSN 2024-12-11", "Beslut om planuppdrag")
    assert not off_topic_pdf("Riktlinjer för avfallsutrymmen")
    assert not off_topic_pdf("Taxa för bygglov 2026")
    assert not off_topic_pdf("Plankarta Kumla 1:2")
    # The section of the URL does not count, only its file name
    assert not off_topic_pdf("https://www.nacka.se/globalassets/nackavattenavfall/dokument/va/ansokan-anslutning.pdf",
                             "Ansökan om anslutning till kommunalt vatten")
    assert off_topic_pdf("https://x.se/dokument/arsredovisning-2026.pdf")


def test_sitemap_with_bad_byte_and_gzip():
    xml = (b'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
           b"<url><loc>https://a.se/\xb4n.html</loc></url><url><loc>https://a.se/bygglov.html</loc></url></urlset>")
    for content in (xml, gzip.compress(xml)):
        assert [loc.text for loc in parse_sitemap(content).iter("{*}loc")][-1] == "https://a.se/bygglov.html"


def test_link_text_with_a_negative_word():
    # Surahammar's home card: the section is on topic although its description lists "livsmedel"
    card = ("Bygg, miljö och boende Bygglov, vägar, boende, stadsutveckling, detaljplaner, vatten, avlopp, felanmälan, "
            "tomter, livsmedel, hälsoskydd, miljöskydd, strandskydd, naturvård")
    assert link_relevance("/bygg-miljo-och-boende.html", card) > 0
    assert link_relevance("/nyheter/ny-detaljplan.html", "Ny detaljplan") < 0  # a negative path still excludes
    assert link_relevance("/tillstand.html", "Alkohol och tobak") < 0


def test_site_index_links():
    assert all(_SITE_INDEX.match(fold(text)) for text in ("Webbkarta", "A-Ö", "Sitemap", "Innehåll A-Ö"))
    assert not _SITE_INDEX.match(fold("Bygga, bo och miljö"))


def test_plan_page_attachments_are_taken():
    """A plan page's PDFs are named after the place or the step: all taken unless off topic; elsewhere a neutral
    name needs a plan hint, and a plan word outweighs a negative one."""
    from corpus.crawl import KommunCrawler

    crawler = KommunCrawler.__new__(KommunCrawler)
    taken, skipped = [], []
    crawler.push = lambda url, *rest: taken.append(url.rsplit("/", 1)[-1])
    crawler.skip_pdf = lambda url, *rest: skipped.append(url.rsplit("/", 1)[-1])
    links = [("https://k.se/download/1/Lagakraftbevis.pdf", "Lagakraftbevis"),
             ("https://k.se/download/2/Protokollsutdrag.pdf", "Protokollsutdrag med antagandebeslutet"),
             ("https://k.se/media/x/1507-280-torsberg-139-mfl.pdf", "Torsberg 1:39 m.fl."),
             ("https://k.se/download/3/Arsredovisning-2024.pdf", "Årsredovisning 2024")]
    for url, anchor in links:
        crawler.take_pdf_link(url, anchor, 5, "https://k.se/detaljplaner/torget", 2, plan_page=True)
    assert taken == ["Lagakraftbevis.pdf", "Protokollsutdrag.pdf", "1507-280-torsberg-139-mfl.pdf"]
    assert skipped == ["Arsredovisning-2024.pdf"]
    taken.clear()
    for url, anchor in links[:3] + [("https://k.se/download/4/Planbeskrivning-Forskolan.pdf", "Planbeskrivning - Förskolan på norr")]:
        crawler.take_pdf_link(url, anchor, 5, "https://k.se/bygga/bygglov", 2)
    assert taken == ["Planbeskrivning-Forskolan.pdf"]  # not a plan page: no hint, or a negative word ("protokoll")


BANNER = ('<div class="js-cookiealert cookiealert" role="region" aria-label="Kakor (cookies)"><p>Kakor på uppsala.se</p>'
          '<p>Vi använder nödvändiga kakor (cookies) för att webbplatsen ska fungera. Vi skulle vilja sätta lite fler '
          'kakor för olika funktioner som hjälper dig som användare.</p></div>')
CONTENT = ("<main><h1>Kullens förskola</h1><p>Aktbeteckning: 0380K-P2024/5</p><p>Skolfastigheter har inkommit med "
           "begäran om planbesked för att möjliggöra en ny förskola med sex till åtta avdelningar med tillräcklig "
           "friyta i Flogsta.</p></main>")


def test_main_text_leaves_the_cookie_banner_out():
    text = main_text(f"<html><body>{BANNER}{CONTENT}</body></html>", "https://www.uppsala.se/kullen/")
    assert "0380K-P2024/5" in text and "Kakor" not in text


def test_main_text_keeps_a_page_wrapped_in_an_element_named_after_cookies():
    long_content = CONTENT.replace("</main>", "<p>" + "Planområdet ligger i Flogsta. " * 100 + "</p></main>")
    text = main_text(f'<html><body><div class="cookie-consent-open">{long_content}</div></body></html>', "https://a.se/")
    assert "0380K-P2024/5" in text


def test_a_stored_banner_text_is_recognised_and_page_text_is_not():
    assert is_banner_text("Kakor på uppsala.se\nVi använder nödvändiga kakor (cookies)...")
    assert not is_banner_text("Kullens förskola\nAktbeteckning: 0380K-P2024/5. Planen gäller kakor? Nej.")


def test_a_plan_page_about_a_school_is_on_topic_and_a_school_page_is_not():
    plan = "bygga-och-bo/detaljplaner-program-och-omradesbestammelser/hitta-detaljplaner/2021/kullens-forskola/"
    assert content_relevance(plan, "Kullens förskola - Uppsala kommun") >= KEEP_SCORE
    assert content_relevance("forskola-och-skola/kullens-forskola/", "Kullens förskola") < 0


def test_main_text_leaves_a_translation_widget_out_and_keeps_a_list_whose_class_names_gdpr():
    languages = "".join(f"<li>Language {n}</li>" for n in range(400))  # Danderyd's list: longer than a banner
    widget = (f'<div class="translateContainer"><div class="gtranslatepanel collapse"><p>Choose language in the '
              f'dropdown below:</p><ul>{languages}</ul></div></div>')
    documents = ('<div class="documentlistgroup GDPRI"><p>Planbeskrivning för Kvarteret Eken, antagen 2024, med '
                 'plankarta och illustrationer över planområdet vid Mörbyskogen.</p></div>')
    page = CONTENT.replace("</main>", "<p>" + "Planområdet ligger i Mörby. " * 120 + f"</p>{documents}</main>")
    text = main_text(f"<html><body>{widget}{page}</body></html>", "https://www.danderyd.se/plan/")
    assert "Choose language" not in text and "Language 7" not in text
    assert "Kvarteret Eken" in text and "0380K-P2024/5" in text


# --- items the new crawl does not find again ---------------------------------------------------------------------

OLD_PDF = {"type": "pdf", "id": "aa", "url": "https://www.orebro.se/download/18.1/Plankarta Tullen 8.pdf", "score": 30}
OLD_PAGE = {"type": "page", "id": "bb", "url": "https://www.orebro.se/lista/detaljplaner/tullen-8.html", "score": 30}
FOUND_PDF = {"type": "pdf", "id": "cc", "url": "https://www.orebro.se/download/18.2/Taxa.pdf", "score": 21}


@pytest.fixture
def web(tmp_path, monkeypatch):
    """Örebro's crawl folder holding the files of OLD_PDF, OLD_PAGE and FOUND_PDF, no extra start pages."""
    out = tmp_path / "web" / "1880"
    for entry in (OLD_PDF, OLD_PAGE, FOUND_PDF):
        path = crawl._item_path(out, entry)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"%PDF-1.7" if entry["type"] == "pdf" else b"{}")
    monkeypatch.setattr(crawl, "WEB_DIR", tmp_path / "web")
    monkeypatch.setattr(crawl, "SEEDS_PATH", tmp_path / "seeds.json")
    return out


def test_an_item_not_found_again_is_carried_with_the_date_it_was_last_seen(web):
    carried = crawl.carried_entries([OLD_PDF, FOUND_PDF], [FOUND_PDF], web)
    assert [(entry["id"], entry["carried"], len(entry["last_seen"])) for entry in carried] == [("aa", True, 10)]


def test_an_item_found_again_under_another_url_form_is_not_carried(web):
    """http/https and www. variants are one resource (url_key)."""
    again = {**OLD_PDF, "id": "dd", "url": OLD_PDF["url"].replace("https://www.", "http://")}
    assert crawl.carried_entries([OLD_PDF], [again], web) == []


def test_an_item_whose_file_is_gone_is_not_carried(web):
    crawl._item_path(web, OLD_PAGE).unlink()
    assert crawl.carried_entries([OLD_PAGE], [], web) == []


def test_a_carried_item_keeps_the_date_it_was_last_seen(web):
    earlier = {**OLD_PDF, "carried": True, "last_seen": "2026-10-23"}
    assert crawl.carried_entries([earlier], [], web)[0]["last_seen"] == "2026-10-23"


def test_skipped_links_and_the_done_line_are_not_carried(web):
    previous = [{"type": "skipped_pdf", "url": "https://www.orebro.se/x.pdf"}, {"done": True, "pages": 1}]
    assert crawl.carried_entries(previous, [], web) == []


def _crawler(status: int) -> crawl.KommunCrawler:
    """Örebro's crawler whose site answers `status` to everything (robots.txt included: no rules)."""
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(status)))
    kommun = {"code": "1880", "short_name": "Örebro", "website": "https://www.orebro.se"}
    return crawl.KommunCrawler(kommun, client, crawl.HostLimiter(0), Namespace(check_carried=True))


def _manifest(path, entries: list[dict]) -> None:
    path.write_text("".join(json.dumps(entry) + "\n" for entry in entries), encoding="utf-8")


def _lines(path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


@pytest.mark.parametrize(("status", "gone"), [(404, 1), (200, 0)])
def test_carrying_into_a_finished_crawl_keeps_its_done_line_last(web, tmp_path, status, gone):
    _manifest(web / "manifest.jsonl", [FOUND_PDF, {"done": True, "pages": 0, "pdfs": 1}])
    _manifest(tmp_path / "1880.jsonl", [OLD_PDF, OLD_PAGE, FOUND_PDF, {"done": True}])
    asyncio.run(_crawler(status).add_carried(tmp_path / "1880.jsonl"))
    lines = _lines(web / "manifest.jsonl")
    assert [line.get("id") for line in lines] == ["cc", "aa", "bb", None]
    assert lines[1]["url_status"] == status
    assert {key: lines[-1][key] for key in ("carried_pages", "carried_pdfs", "carried_gone")} == \
        {"carried_pages": 1, "carried_pdfs": 1, "carried_gone": 2 * gone}


def test_carrying_twice_adds_nothing_the_second_time(web, tmp_path):
    _manifest(web / "manifest.jsonl", [FOUND_PDF, {"done": True}])
    _manifest(tmp_path / "1880.jsonl", [OLD_PDF, {"done": True}])
    asyncio.run(_crawler(200).add_carried(tmp_path / "1880.jsonl"))
    asyncio.run(_crawler(200).add_carried(tmp_path / "1880.jsonl"))
    assert [line.get("id") for line in _lines(web / "manifest.jsonl")] == ["cc", "aa", None]


def test_a_seed_on_another_host_makes_that_host_internal(web):
    crawl.SEEDS_PATH.write_text(json.dumps({"_doc": "notes", "1880": ["https://planer.orebro-kommun.se/lista"]}),
                                encoding="utf-8")
    crawler = _crawler(200)
    assert crawler.seeds == ["https://planer.orebro-kommun.se/lista"]
    assert crawler.is_internal("https://planer.orebro-kommun.se/plan/12")
