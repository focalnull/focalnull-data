import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import fetch_wikidata_details as d  # noqa: E402


def item(prop, qid, rank="normal", quals=None, sid="x"):
    statement = {"id": sid, "rank": rank, "mainsnak": {
        "snaktype": "value", "property": prop,
        "datavalue": {"type": "wikibase-entityid", "value": {"entity-type": "item", "id": qid}}}}
    if quals:
        statement["qualifiers"] = quals
    return statement


def qual(prop, qid):
    return {"snaktype": "value", "property": prop,
            "datavalue": {"type": "wikibase-entityid", "value": {"id": qid}}}


def date(time, precision, rank="normal", quals=None, sid="Q1$a"):
    statement = {"id": sid, "rank": rank, "mainsnak": {
        "snaktype": "value", "property": "P577",
        "datavalue": {"type": "time", "value": {
            "time": time, "precision": precision,
            "calendarmodel": "http://www.wikidata.org/entity/Q1985727"}}}}
    if quals:
        statement["qualifiers"] = quals
    return statement


def string(prop, value, rank="normal", quals=None):
    statement = {"rank": rank, "mainsnak": {"snaktype": "value", "property": prop,
                                            "datavalue": {"type": "string", "value": value}}}
    if quals:
        statement["qualifiers"] = quals
    return statement


# Shaped like Baldur's Gate 3 (Q64441774) as wbgetentities returned it on 17 Nov 2026.
BG3 = {
    "id": "Q64441774", "lastrevid": 2570088067, "modified": "2026-11-16T01:21:46Z",
    "labels": {"mul": {"language": "mul", "value": "Baldur's Gate 3"},
               "ru": {"language": "ru", "value": "Baldur's Gate III"}},
    "aliases": {"en": [{"language": "en", "value": "BG3"}]},
    "descriptions": {"en": {"language": "en", "value": "2023 role-playing video game"}},
    "sitelinks": {"enwiki": {"site": "enwiki", "title": "Baldur's Gate 3"}},
    "claims": {
        "P31": [item("P31", "Q7889")],
        "P400": [item("P400", "Q1406"), item("P400", "Q14116"), item("P400", "Q1", rank="deprecated")],
        "P178": [item("P178", "Q2001")],
        "P123": [item("P123", "Q2001")],
        "P179": [item("P179", "Q2640148", quals={"P1545": [{"snaktype": "value", "datavalue": {
            "type": "string", "value": "3"}}]})],
        "P155": [item("P155", "Q804859")],
        "P18": [string("P18", "Baldur's Gate 3 logo.png")],
        "P1651": [string("P1651", "old"), string("P1651", "new", rank="preferred")],
        "P856": [string("P856", "https://old.example", quals={"P582": [{"snaktype": "value", "datavalue": {
                     "type": "time", "value": {"time": "+2020-00-00T00:00:00Z"}}}]}),
                 string("P856", "https://baldursgate3.game")],
        "P577": [
            date("+2020-10-06T00:00:00Z", 11, quals={
                "P3831": [qual("P3831", "Q17042291")],
                "P400": [qual("P400", "Q1406"), qual("P400", "Q14116")]}, sid="Q64441774$a"),
            date("+2023-08-03T00:00:00Z", 11, rank="preferred", quals={
                "P3831": [qual("P3831", "Q116856827")], "P400": [qual("P400", "Q1406")]}, sid="Q64441774$b"),
            date("+2023-09-00T00:00:00Z", 10, quals={"P291": [qual("P291", "Q46")]}, sid="Q64441774$c"),
            date("+2019-00-00T00:00:00Z", 9, rank="deprecated", sid="Q64441774$d"),
            {"rank": "normal", "mainsnak": {"snaktype": "somevalue", "property": "P577"}},
        ],
    },
}


class StoreIdTests(unittest.TestCase):
    """C191 (Vic, 9 Dec 2026): Epic, Microsoft Store and PlayStation Store IDs, so DropSlate's Where to
    buy reaches beyond Steam, GOG and the eShop. Identifiers only -- they point to the store's page."""

    def record(self, claims):
        entity = {"id": "Q1", "lastrevid": 1, "modified": "2026-12-09T00:00:00Z",
                  "claims": {"P31": [item("P31", "Q7889")], **claims}}
        return d.game_record(entity, {"Q7889"}, set())

    def test_the_three_store_ids_are_kept(self):
        record = self.record({"P6278": [string("P6278", "fortnite")],
                              "P5885": [string("P5885", "9nblggh4r315")],
                              "P12332": [string("P12332", "10002694"), string("P12332", "201930", rank="deprecated")]})
        self.assertEqual(record["epic"], ["fortnite"])
        self.assertEqual(record["msstore"], ["9nblggh4r315"])
        self.assertEqual(record["psstore"], ["10002694"])     # a deprecated ID is never a link

    def test_the_regional_playstation_product_ids_are_not_read(self):
        # P5944 / P5971 / P5999 are per-region product IDs; the concept ID's link works everywhere.
        record = self.record({"P5971": [string("P5971", "EP0001-CUSA00001_00-0000000000000001")]})
        self.assertNotIn("psstore", record)

    def test_a_game_on_no_such_store_carries_no_key(self):
        record = self.record({})
        for key in ("epic", "msstore", "psstore"):
            self.assertNotIn(key, record)


class SoundtrackTests(unittest.TestCase):
    """C153 (Vic, 8 Dec 2026): a game's music, so an official soundtrack can be identified rather than
    searched for. Both claims sit on the game entity the run already fetches, so they cost no request."""

    def record(self, claims):
        entity = {"id": "Q1", "lastrevid": 1, "modified": "2026-12-08T00:00:00Z",
                  "claims": {"P31": [item("P31", "Q7889")], **claims}}
        return d.game_record(entity, {"Q7889"}, set())

    def test_the_composer_and_the_soundtrack_album_are_kept(self):
        record = self.record({"P86": [item("P86", "Q573455")],
                              "P406": [item("P406", "Q123456")]})
        self.assertEqual(record["composers"], ["Q573455"])
        self.assertEqual(record["soundtracks"], ["Q123456"])

    def test_a_game_with_no_music_carries_neither_key(self):
        record = self.record({})
        self.assertNotIn("composers", record)
        self.assertNotIn("soundtracks", record)

    def test_both_are_resolved_to_names_so_the_album_can_be_shown(self):
        # Without this, DropSlate would hold bare Q-IDs and have nothing to print.
        self.assertIn("composers", d.ITEM_FIELDS)
        self.assertIn("soundtracks", d.ITEM_FIELDS)
        items, companies = d.referenced_items(
            {"composers": ["Q573455"], "soundtracks": ["Q123456"]})
        self.assertEqual(items, {"Q573455", "Q123456"})
        # Neither is a company, so neither reaches the Commons-logo step.
        self.assertEqual(companies, set())

    def test_an_album_is_never_mistaken_for_a_linked_game(self):
        # P406 deliberately stays out of RELATIONS: focalnull-web reads that field as links between
        # games (series, based on, follows), and an album id there would be imported as a game.
        self.assertNotIn("P406", d.RELATIONS)
        self.assertNotIn("P86", d.RELATIONS)


class DetailTests(unittest.TestCase):
    def setUp(self):
        self.record = d.game_record(BG3, {"Q7889"}, {"Q1066707"})

    def test_times_are_written_like_the_query_service(self):
        self.assertEqual(d.normalise_time("+2021-10-00T00:00:00Z"), "2021-10-01T00:00:00Z")
        self.assertEqual(d.normalise_time("+2002-00-00T00:00:00Z"), "2002-01-01T00:00:00Z")
        self.assertEqual(d.normalise_time("-0500-00-00T00:00:00Z"), "-0500-01-01T00:00:00Z")
        with self.assertRaises(d.ShapeError):
            d.normalise_time("2021")

    def test_release_dates_keep_precision_rank_and_qualifiers(self):
        dates = self.record["release_dates"]
        self.assertEqual([x["statement"] for x in dates], ["Q64441774$a", "Q64441774$b", "Q64441774$c"])
        self.assertEqual(dates[0], {"statement": "Q64441774$a", "time": "2020-10-06T00:00:00Z",
                                    "precision": 11, "rank": "normal",
                                    "qualifiers": {"P3831": ["Q17042291"], "P400": ["Q1406", "Q14116"]}})
        self.assertEqual(dates[1]["rank"], "preferred")
        self.assertEqual(dates[2]["time"], "2023-09-01T00:00:00Z")
        self.assertEqual(dates[2]["precision"], 10)
        self.assertEqual(dates[2]["qualifiers"], {"P291": ["Q46"]})

    def test_simple_facts(self):
        r = self.record
        self.assertEqual(r["platforms"], ["Q1406", "Q14116"])  # deprecated left out
        self.assertEqual(r["developers"], ["Q2001"])
        self.assertEqual(r["series"], ["Q2640148"])
        self.assertEqual(r["youtube"], ["new"])  # preferred wins
        self.assertEqual(r["official_websites"], ["https://baldursgate3.game"])  # ended site left out
        self.assertEqual(r["relations"], {"P179": [{"id": "Q2640148", "ordinal": "3"}],
                                          "P155": [{"id": "Q804859"}]})
        self.assertEqual(r["enwiki"], "Baldur's Gate 3")
        self.assertEqual(r["commons_images"], ["Baldur's Gate 3 logo.png"])
        self.assertEqual(r["labels"], {"mul": "Baldur's Gate 3", "ru": "Baldur's Gate III"})
        self.assertEqual(r["aliases"], {"en": ["BG3"]})
        self.assertTrue(r["is_game"])
        self.assertEqual(r["lastrevid"], 2570088067)

    def test_based_on_keeps_its_role(self):
        # Ocarina of Time 3D: based on Ocarina of Time, role "video game remake" (Q65963104).
        entity = json.loads(json.dumps(BG3))
        entity["claims"]["P144"] = [
            item("P144", "Q213911", quals={"P2868": [qual("P2868", "Q65963104")]}),
            item("P144", "Q5"),
        ]
        # A role on another link is not copied (only "based on" carries one).
        entity["claims"]["P155"] = [item("P155", "Q804859", quals={"P2868": [qual("P2868", "Q1")]})]
        record = d.game_record(entity, {"Q7889"}, set())
        self.assertEqual(record["relations"]["P144"], [{"id": "Q213911", "role": ["Q65963104"]}, {"id": "Q5"}])
        self.assertEqual(record["relations"]["P155"], [{"id": "Q804859"}])
        items, _ = d.referenced_items(record)
        self.assertIn("Q65963104", items)  # its label goes into labels.json

    def test_series_qualifiers_give_the_story_order(self):
        # C189 (Vic, 9 Dec 2026): GTA VI (Q23648408) states "follows GTA V" and "follows GTA Online" only as
        # qualifiers on "part of the series"; 2,338 catalogue games were in the same position on 9 Dec.
        entity = json.loads(json.dumps(BG3))
        entity["claims"]["P179"] = [item("P179", "Q132730", quals={
            "P155": [qual("P155", "Q17452"), qual("P155", "Q14594724"), qual("P155", "Q804859")],
            "P156": [qual("P156", "Q999")]})]
        record = d.game_record(entity, {"Q7889"}, set())
        self.assertEqual(record["relations"]["P179"], [{"id": "Q132730"}])
        self.assertEqual(record["relations"]["P155"], [{"id": "Q804859"},          # stated on its own: kept once
                                                       {"id": "Q17452", "via": "P179"},
                                                       {"id": "Q14594724", "via": "P179"}])
        self.assertEqual(record["relations"]["P156"], [{"id": "Q999", "via": "P179"}])
        items, _ = d.referenced_items(record)
        self.assertIn("Q17452", items)                                           # its name goes into labels.json

    def test_a_game_without_series_qualifiers_is_unchanged(self):
        record = d.game_record(json.loads(json.dumps(BG3)), {"Q7889"}, set())
        self.assertNotIn("via", json.dumps(record["relations"]))

    def test_expansions_are_not_games(self):
        entity = json.loads(json.dumps(BG3))
        entity["claims"]["P31"].append(item("P31", "Q1066707"))
        self.assertFalse(d.game_record(entity, {"Q7889"}, {"Q1066707"})["is_game"])

    def test_all_labels_kept_when_no_english_name(self):
        entity = json.loads(json.dumps(BG3))
        entity["labels"] = {"ja": {"value": "ゲーム"}, "ar": {"value": "لعبة"}}
        self.assertEqual(d.game_record(entity, {"Q7889"}, set())["labels"], {"ar": "لعبة", "ja": "ゲーム"})

    def test_referenced_items_and_companies(self):
        items, companies = d.referenced_items(self.record)
        self.assertEqual(companies, {"Q2001"})
        self.assertTrue({"Q1406", "Q14116", "Q17042291", "Q116856827", "Q46", "Q804859", "Q7889"} <= items)

    def test_redirects_and_deleted_items_are_skipped(self):
        reply = {"entities": {"Q64441774": BG3, "Q5": {"id": "Q5", "missing": ""},
                              "Q9": dict(BG3, id="Q9")}}
        with mock.patch.object(d, "request_json", return_value=reply):
            records, skipped = d.fetch_games(["Q64441774", "Q5", "Q6"], {"Q7889"}, set())
        self.assertEqual([r["id"] for r in records], ["Q64441774"])
        self.assertEqual(skipped, 2)

    def test_api_errors_and_odd_shapes_stop(self):
        with mock.patch.object(d, "request_json", return_value={"error": {"code": "x"}}):
            with self.assertRaises(d.ShapeError):
                d.get_entities(["Q1"], "labels", "en")
        with mock.patch.object(d, "request_json", return_value={"entities": []}):
            with self.assertRaises(d.ShapeError):
                d.get_entities(["Q1"], "labels", "en")
        with self.assertRaises(d.ShapeError):
            d.game_record({"id": "Q1", "claims": []}, set(), set())

    def test_labels_include_company_logos(self):
        reply_companies = {"entities": {"Q2001": {"id": "Q2001", "labels": {"en": {"value": "Larian Studios"}},
                                                  "claims": {"P154": [string("P154", "Larian.svg")]}}}}
        reply_other = {"entities": {"Q1406": {"id": "Q1406", "labels": {"en": {"value": "Microsoft Windows"},
                                                                         "fr": {"value": "x"}}}}}
        with mock.patch.object(d, "request_json", side_effect=[reply_companies, reply_other]), \
                mock.patch.object(d.time, "sleep"):
            labels = d.fetch_labels(["Q1406", "Q2001"], {"Q2001"}, pause=0)
        self.assertEqual(labels, {"Q2001": {"en": "Larian Studios", "logo": "Larian.svg"},
                                  "Q1406": {"en": "Microsoft Windows"}})

    def test_labels_include_a_company_youtube_channel(self):
        # C70: a well-formed channel ID (P2397) is kept; malformed values are dropped.
        claims = {"P2397": [string("P2397", "UCmm_mBH_eaDfXZJVMkM7MLQ")]}
        bad = {"P2397": [string("P2397", "larianstudios")]}
        reply = {"entities": {"Q2001": {"id": "Q2001", "labels": {"en": {"value": "Larian Studios"}}, "claims": claims},
                              "Q2002": {"id": "Q2002", "labels": {"en": {"value": "Other"}}, "claims": bad}}}
        with mock.patch.object(d, "request_json", side_effect=[reply]), mock.patch.object(d.time, "sleep"):
            labels = d.fetch_labels(["Q2001", "Q2002"], {"Q2001", "Q2002"}, pause=0)
        self.assertEqual(labels["Q2001"], {"en": "Larian Studios", "youtube": "UCmm_mBH_eaDfXZJVMkM7MLQ"})
        self.assertEqual(labels["Q2002"], {"en": "Other"})

    def test_files_are_valid_json_one_entry_per_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(d, "GAMES", Path(tmp) / "games"), \
                    mock.patch.object(d, "LABELS", Path(tmp) / "labels.json"):
                d.write_bucket("774", [self.record, {"id": "Q774", "is_game": True}])
                text = (Path(tmp) / "games" / "774.json").read_text(encoding="utf-8")
                self.assertEqual([r["id"] for r in json.loads(text)], ["Q774", "Q64441774"])
                self.assertEqual(len(text.splitlines()), 4)
                d.write_labels({"Q20": {"en": "b"}, "Q3": {"en": "a"}}, "2026-11-17")
                self.assertEqual(d.read_labels(), {"Q3": {"en": "a"}, "Q20": {"en": "b"}})


if __name__ == "__main__":
    unittest.main()
