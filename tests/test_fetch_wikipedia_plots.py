import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import fetch_wikipedia_plots as p  # noqa: E402

# Markup shapes copied from real `action=parse&prop=text&section=N` replies read on 29 Nov 2026
# (Hollow Knight, Disco Elysium, Red Dead Redemption 2, Portal, Outer Wilds); the words are placeholders.
HEADING = '<div class="mw-heading mw-heading2"><h2 id="Plot">Plot</h2></div>\n'
REF = ('<sup id="cite&#95;ref-1" class="reference"><a href="#cite_note-1"><span class="cite-bracket">&#91;</span>'
       '1<span class="cite-bracket">&#93;</span></a></sup>')
STYLE = '<style data-mw-deduplicate="TemplateStyles:r1">.mw-parser-output .hatnote{font-style:italic}</style>'
HATNOTE = '<div role="note" class="hatnote navigation-not-searchable">"Somewhere" redirects here. For the town, see <a href="/wiki/X">X</a>.</div>\n'
FIGURE = ('<figure class="mw-default-size" typeof="mw:File/Thumb"><a href="/wiki/File:Map.webp"><img src="//x/Map.webp" '
          'width="250" height="167" /></a><figcaption>The map of the system seen from the ship</figcaption></figure>\n')
TOC = ('<div id="toc" class="toc" role="navigation"><div class="toctitle"><h2 id="mw-toc-heading">Contents</h2></div>\n'
       '<ul>\n<li class="toclevel-1"><a href="#Plot"><span class="toctext">Plot</span></a></li>\n</ul>\n</div>\n')
SENTENCE = "The traveller wakes in a quiet valley town above the ruins of an old kingdom"


def section(*parts):
    return '<div class="mw-content-ltr mw-parser-output" lang="en" dir="ltr">' + "".join(parts) + "</div>"


class ParagraphTests(unittest.TestCase):
    def test_reference_markers_and_links_become_plain_text(self):
        html = section(HEADING, f'<p><i>Game</i> begins. {SENTENCE}, <a href="/wiki/Undead">undeath</a> spreads.{REF}\n</p>')
        self.assertEqual(p.first_paragraph(html), f"Game begins. {SENTENCE}, undeath spreads.")

    def test_hatnote_style_figure_and_contents_box_are_skipped(self):
        html = section(TOC, HEADING, FIGURE, '<div class="mw-heading mw-heading3"><h3 id="Setting">Setting</h3></div>\n',
                       STYLE, HATNOTE, f"<p>{SENTENCE} and its six thousand years of history.{REF}\n</p><p>Second.</p>")
        self.assertEqual(p.first_paragraph(html), f"{SENTENCE} and its six thousand years of history.")

    def test_a_short_stray_paragraph_is_passed_over(self):
        html = section(HEADING, "<p>See below.</p>", f"<p>{SENTENCE}, where the story starts.</p>")
        self.assertEqual(p.first_paragraph(html), f"{SENTENCE}, where the story starts.")

    def test_no_paragraph_means_no_text(self):
        self.assertEqual(p.first_paragraph(section(HEADING, FIGURE, "<ul><li>A list only</li></ul>")), "")

    def test_very_long_paragraph_is_cut_at_a_sentence(self):
        long = " ".join([f"Sentence number {n} tells a little more of the story." for n in range(80)])
        text = p.trim(long)
        self.assertLessEqual(len(text), p.MAX_PARAGRAPH)
        self.assertTrue(text.endswith("story."))


class SectionTests(unittest.TestCase):
    def test_top_level_plot_like_headings_only(self):
        sections = [{"level": "2", "line": "Gameplay", "index": "1"},
                    {"level": "3", "line": "Story", "index": "2"},
                    {"level": "2", "line": "<i>Synopsis</i>", "index": "3"}]
        self.assertEqual(p.plot_section(sections), ("Synopsis", "3"))

    def test_narrative_counts_but_setting_alone_does_not(self):
        # Baldur's Gate 3 (29 Nov 2026): Gameplay | Narrative | Development …
        self.assertEqual(p.plot_section([{"level": "2", "line": "Narrative", "index": "2"}]), ("Narrative", "2"))
        self.assertIsNone(p.plot_section([{"level": "2", "line": "Setting", "index": "2"},
                                          {"level": "2", "line": "Characters", "index": "3"}]))

    def test_sports_game_without_a_plot(self):
        sections = [{"level": "2", "line": "Features", "index": "1"}, {"level": "2", "line": "Release", "index": "8"}]
        self.assertIsNone(p.plot_section(sections))


class InfoTests(unittest.TestCase):
    def test_missing_and_redirect_titles_are_skipped_and_never_followed(self):
        reply = {"query": {"normalized": [{"from": "half-Life 2", "to": "Half-Life 2"}], "pages": [
            {"ns": 0, "title": "No such page", "missing": True},
            {"pageid": 575509, "title": "Half-Life 2", "lastrevid": 1386759112},
            {"pageid": 840355, "title": "Half Life 2", "lastrevid": 1307093492, "redirect": True}]}}
        with mock.patch.object(p, "api_json", return_value=reply):
            info = p.article_info(["No such page", "half-Life 2", "Half Life 2"])
        self.assertEqual(info, {"No such page": {"skip": "missing"}, "half-Life 2": {"revid": 1386759112},
                                "Half Life 2": {"skip": "redirect"}})

    def test_read_plot_never_asks_mediawiki_to_follow_redirects(self):
        calls = []

        def fake(base, params):
            calls.append(params)
            if params["prop"] == "sections|revid":
                return {"parse": {"revid": 7, "sections": [{"level": "2", "line": "Plot", "index": "2"}]}}
            return {"parse": {"text": section(HEADING, f"<p>{SENTENCE}.</p>")}}

        with mock.patch.object(p, "api_json", side_effect=fake):
            self.assertEqual(p.read_plot("Game"), {"revid": 7, "heading": "Plot", "text": f"{SENTENCE}."})
        self.assertTrue(all("redirects" not in params for params in calls))


class PlanTests(unittest.TestCase):
    def test_best_known_first_then_changed_articles_oldest_first(self):
        details = {"Q1": {"enwiki": "One"}, "Q2": {"enwiki": "Two"}, "Q3": {"enwiki": "Three"},
                   "Q4": {"enwiki": "Four"}, "Q5": {}}
        games = p.candidates(details, {"Q2": 900, "Q1": 50})
        self.assertEqual([q for q, _ in games], ["Q2", "Q1", "Q3", "Q4"])
        info = {"Two": {"revid": 2}, "One": {"revid": 11}, "Three": {"revid": 3}, "Four": {"skip": "redirect"}}
        stored = {"Q1": {"title": "One", "revid": 10, "checked": "2026-11-20"},
                  "Q3": {"title": "Three", "revid": 3, "checked": "2026-11-01"}}
        todo, dropped = p.plan(games, info, stored, 0)
        self.assertEqual(todo, [("Q2", "Two"), ("Q1", "One")])
        self.assertEqual(dropped, {"Q4": "redirect"})
        self.assertEqual(p.plan(games, info, stored, 1)[0], [("Q2", "Two")])

    def test_a_renamed_article_is_read_again(self):
        stored = {"Q1": {"title": "Old name", "revid": 5}}
        todo, _ = p.plan([("Q1", "New name")], {"New name": {"revid": 5}}, stored, 0)
        self.assertEqual(todo, [("Q1", "New name")])


class RunTests(unittest.TestCase):
    def test_one_failing_article_never_stops_the_run_and_output_is_one_game_per_line(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "plots.json"
            details = {"Q10": {"id": "Q10", "enwiki": "Good"}, "Q2": {"id": "Q2", "enwiki": "Broken"},
                       "Q3": {"id": "Q3", "enwiki": "Sports"}}

            def read_plot(title):
                if title == "Broken":
                    raise ValueError("bad reply")
                return {"revid": 1, "heading": "Plot", "text": "Text."} if title == "Good" else {"revid": 2}

            with mock.patch.object(p, "OUT", out), mock.patch.object(p, "read_details", return_value=details), \
                    mock.patch.object(p, "read_json", return_value={"games": {}}), \
                    mock.patch.object(p, "article_info", return_value={t: {"revid": 1} for t in ("Good", "Broken", "Sports")}), \
                    mock.patch.object(p, "read_plot", side_effect=read_plot), mock.patch.object(p, "load", return_value={}):
                self.assertEqual(p.main([]), 0)
            text = out.read_text(encoding="utf-8")
            data = json.loads(text)
            self.assertEqual(sorted(data["games"]), ["Q10", "Q3"])
            self.assertEqual(data["games"]["Q10"]["text"], "Text.")
            self.assertNotIn("text", data["games"]["Q3"])
            self.assertEqual(text.splitlines()[1][:6], '"Q3": ')  # numeric order, one game per line


if __name__ == "__main__":
    unittest.main()
