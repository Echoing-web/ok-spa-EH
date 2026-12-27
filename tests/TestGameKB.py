"""Tests for the offline game-data knowledge base and the official card facts."""

import csv
import hashlib
import io
import json
import sqlite3
import struct
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from src.cardgame import market, name_check
from tools.game_kb import cli as kb_cli
from tools.game_kb import build as gb
from tools.game_kb import conversation_kb as ck
from tools.game_kb import export_knowledge as ek
from tools.game_kb import hotel_supplement as hs
from tools.game_kb.textutil import clean_rich_text, normalize_newlines

REPO = Path(__file__).resolve().parents[1]
FACTS = REPO / "src" / "cardgame" / "official_facts.json"


class TextUtilTests(unittest.TestCase):
    def test_rich_tags_are_removed_and_placeholders_survive(self):
        raw = "每使用<H_Yellow_30_A>{0}</>枚<hyperlink id=\"310\">火漆印章</>，\r\n获得<H_Red_30_A>x{1}</>可信度"
        self.assertEqual(
            clean_rich_text(raw), "每使用{0}枚火漆印章，\n获得x{1}可信度"
        )

    def test_plain_less_than_is_not_treated_as_a_tag(self):
        self.assertEqual(clean_rich_text("a < b 且 c > d"), "a < b 且 c > d")
        self.assertEqual(normalize_newlines("a\r\nb\rc"), "a\nb\nc")

    def test_underscore_style_tags_are_removed(self):
        self.assertEqual(clean_rich_text("消耗<_S_Red36_B> x{0}</>获取奖励"), "消耗 x{0}获取奖励")
        self.assertEqual(clean_rich_text("<_H_Title30>{0}</>"), "{0}")
        self.assertEqual(clean_rich_text("<S_White22_0.3>提示</><Highlight22.5>重点</>"), "提示重点")


class RenderDisplayTests(unittest.TestCase):
    def test_numeric_values_fill_placeholders(self):
        self.assertEqual(
            ek.render_display("有{0}%概率提升，+{1}可信度", ["25", "1.5"]),
            ("有25%概率提升，+1.5可信度", []),
        )

    def test_text_without_placeholders_renders_as_is(self):
        self.assertEqual(ek.render_display("每张打出的传闻都会被计分", []), ("每张打出的传闻都会被计分", []))

    def test_missing_parameter_is_reported_not_guessed(self):
        display, issues = ek.render_display("获得x{0}可信度，线索最高{1}", ["0.3"])
        self.assertIsNone(display)
        self.assertEqual(issues, [{"kind": "missing_param", "placeholder": 1}])

    def test_non_numeric_parameter_is_reported(self):
        display, issues = ek.render_display("额外触发{0}次", ["A", "9"])
        self.assertIsNone(display)
        self.assertEqual(
            issues, [{"kind": "non_numeric_param", "placeholder": 0, "value": "A"}]
        )

    def test_repeated_placeholder_reports_once(self):
        _, issues = ek.render_display("{0}与{0}", ["1"])
        self.assertEqual(issues, [])
        _, issues = ek.render_display("{0}与{0}", [])
        self.assertEqual(issues, [{"kind": "missing_param", "placeholder": 0}])


def _synthetic_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.executescript(
            """
            CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE cfg_tables(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
            CREATE TABLE cfg_rows(table_id INTEGER NOT NULL, row_key TEXT NOT NULL, data_json TEXT NOT NULL,
                                  PRIMARY KEY(table_id, row_key));
            CREATE TABLE texts(name TEXT NOT NULL, id INTEGER NOT NULL, text TEXT NOT NULL, clean TEXT NOT NULL,
                               variant_count INTEGER NOT NULL, PRIMARY KEY(name, id));
            """
        )
        conn.executemany(
            "INSERT INTO meta(key, value) VALUES(?, ?)",
            [
                ("schema_version", "1"),
                ("version", "版本_test"),
                ("zip_name", "test.zip"),
                ("zip_sha256", "deadbeef"),
                ("stats", '{"files": 3}'),
                ("built_at", "2026-01-01T00:00:00+08:00"),
            ],
        )
        tables = [
            "p_balatrojokerstable", "p_balatrotarotstable", "p_balatroplanetstable",
            "c_balatrohandstable", "c_balatropokerbufftable", "c_balatroconstconfig",
            "c_balatroeditionconstconfig", "c_balatroplayerdisplaytable",
            "p_balatroconst", "c_balatrodecktable",
        ]
        conn.executemany("INSERT INTO cfg_tables(id, name) VALUES(?, ?)", list(enumerate(tables, 1)))
        rows = {
            1: [  # jokers
                {"ID": 1, "Type": 2, "Quality": 1, "BuyPrice": [5, 7, 8, 10, 10], "SellPrice": [2, 3, 4, 5, 5],
                 "Param": ["3"], "CardName_zh": "霜冠", "DescID_zh": "雪花传闻计分时<H_Blue_30_A>+{0}</>可信度"},
                {"ID": 16, "Type": 50, "Quality": 2, "BuyPrice": [6, 8, 9, 11, 11], "SellPrice": [3, 4, 4, 5, 5],
                 "Param": ["3"], "CardName_zh": "漆冠", "DescID_zh": "每使用{0}枚印章获得<H_Red_30_A>x{1}</>可信度"},
            ],
            2: [  # tarots
                {"ID": 1, "Type": 1, "Quality": 3, "UseCount": 2, "BuyPrice": 3, "SellPrice": 1,
                 "CardName_zh": "赋权", "DescID": 111},
                {"ID": 4, "Type": 4, "Quality": 3, "BuyPrice": 4, "SellPrice": 3,
                 "CardName_zh": "溢流", "DescID": 112, "Param": 5},
            ],
            3: [  # planets
                {"ID": 1, "Type": 1, "Quality": 3, "BuyPrice": 3, "SellPrice": 1, "CardName_zh": "琥珀",
                 "DescID": 113, "TargetHandType": [11]},
            ],
            4: [  # hands
                {"ID": 1, "Type": 11, "Priority": 12, "MinumCardNum": 2, "Score": 30, "Rate": 2,
                 "GrowthScore": 15, "GrowthRate": 2, "CaseName_zh": "成对", "DescID_zh": "2张同点数"},
            ],
            5: [  # buffs
                {"ID": 1, "Type": 2, "Param": ["30"], "CaseName_zh": "劫夺", "DescID": [114]},
            ],
            6: [  # constants
                {"ID": 1, "Key": "FoilChips", "Value": "50"},
            ],
            7: [  # editions
                {"ID": 1, "Key": "Foil", "Value": ["mat_h", "mat_v"]},
            ],
            8: [  # players
                {"ID": 1, "CharacterID": 1504, "Sort": 1, "EffectName_zh": "孤棘牌组", "EffectDesc_zh": "开局时+10线索"},
            ],
            9: [  # rules
                {"ID": 6, "Key": "InitialHands", "Value": "4"},
            ],
            10: [  # starting deck
                {"ID": 10101, "DeckID": 101, "PokerSuit": 2, "PokerPoint": 1},
                {"ID": 10102, "DeckID": 101, "PokerSuit": 1, "PokerPoint": 13},
            ],
        }
        for tid, items in rows.items():
            for item in items:
                conn.execute(
                    "INSERT INTO cfg_rows(table_id, row_key, data_json) VALUES(?, ?, ?)",
                    (tid, str(item["ID"]), json.dumps(item, ensure_ascii=False)),
                )
        conn.executemany(
            "INSERT INTO texts(name, id, text, clean, variant_count) VALUES('c_zh', ?, ?, ?, 1)",
            [
                (111, "为{0}张选定传闻添加印记", "为{0}张选定传闻添加印记"),
                (112, "秘密线索数量加倍，最高{0}", "秘密线索数量加倍，最高{0}"),
                (113, "提升成对等级，+{0}传闻+{1}可信度", "提升成对等级，+{0}传闻+{1}可信度"),
                (114, "劫夺：+{0}传闻", "劫夺：+{0}传闻"),
            ],
        )
        conn.commit()
    finally:
        conn.close()


class ExportSyntheticTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.db = self.tmp / "kb.sqlite"
        _synthetic_db(self.db)

    def tearDown(self):
        self._tmp.cleanup()

    def test_export_resolves_displays_and_reports_unsolved_placeholders(self):
        dest, facts_dest = self.tmp / "k.json", self.tmp / "f.json"
        summary = ek.export_cardgame_knowledge(self.db, dest, facts_dest)
        self.assertEqual(summary["dest"], str(dest))
        self.assertEqual(summary["facts_dest"], str(facts_dest))
        self.assertEqual(
            summary["counts"],
            {"constants": 1, "rules": 1, "decks": 1, "editions": 1, "hands": 1, "buffs": 1, "jokers": 2,
             "tarots": 2, "planets": 1, "players": 1, "text_issues": 2},
        )
        data = json.loads(dest.read_text(encoding="utf-8"))
        self.assertEqual(data["schema"], ek.KNOWLEDGE_SCHEMA)
        self.assertEqual(data["source"]["sha256"], "deadbeef")

        jokers = {j["id"]: j for j in data["jokers"]}
        self.assertEqual(jokers[1]["display"], "雪花传闻计分时+3可信度")
        self.assertEqual(jokers[1]["description"], "雪花传闻计分时+{0}可信度")
        self.assertIsNone(jokers[16]["display"])
        self.assertEqual(jokers[16]["params"], ["3"])
        self.assertEqual(jokers[16]["buy_prices"], [6, 8, 9, 11, 11])

        tarots = {t["id"]: t for t in data["tarots"]}
        self.assertEqual(tarots[1]["params"], [])  # 标量/缺失统一成列表
        self.assertEqual(tarots[1]["display"], "为2张选定传闻添加印记")
        self.assertIsNone(tarots[4]["display"])
        self.assertEqual(tarots[4]["params"], ["5"])

        planet = data["planets"][0]
        self.assertEqual(planet["target_hand_type"], [11])
        self.assertEqual((planet["hand"], planet["growth_chips"], planet["growth_mult"]), ("成对", 15, 2))
        self.assertEqual(planet["display"], "提升成对等级，+15传闻+2可信度")

        buff = data["buffs"][0]
        self.assertEqual(buff["descriptions"], ["劫夺：+{0}传闻"])
        self.assertEqual(buff["displays"], ["劫夺：+30传闻"])

        self.assertEqual(data["players"][0]["effect"], "开局时+10线索")
        self.assertEqual(data["editions"], {"Foil": ["mat_h", "mat_v"]})
        self.assertEqual(data["constants"], [{"id": 1, "key": "FoilChips", "value": "50"}])
        self.assertEqual(data["rules"], [{"id": 6, "key": "InitialHands", "value": "4"}])
        self.assertEqual(
            data["decks"],
            [{"deck_id": 101, "cards": [{"suit": 2, "point": 1}, {"suit": 1, "point": 13}]}],
        )

        kinds = [(i["table"], i["id"], i["kind"], i["placeholder"]) for i in data["text_issues"]]
        self.assertEqual(
            kinds,
            [
                (ek.JOKER_TABLE, 16, "missing_param", 1),
                (ek.TAROT_TABLE, 4, "missing_param", 0),
            ],
        )

    def test_facts_strip_all_official_prose(self):
        dest, facts_dest = self.tmp / "k.json", self.tmp / "f.json"
        ek.export_cardgame_knowledge(self.db, dest, facts_dest)
        facts = json.loads(facts_dest.read_text(encoding="utf-8"))
        self.assertEqual(facts["schema"], "ok-spa.cardgame.official-facts/1")
        self.assertEqual(facts["source"], {"version": "版本_test", "sha256": "deadbeef"})
        text = json.dumps(facts, ensure_ascii=False)
        for prose in ("雪花传闻", "每使用", "选定传闻", "提升成对", "描述", "印记", "开局时"):
            self.assertNotIn(prose, text)
        self.assertEqual(facts["jokers"][0]["params"], ["3"])
        self.assertEqual(facts["players"], [{"character_id": 1504, "name": "孤棘牌组", "sort": 1}])
        self.assertEqual(facts["rules"], {"InitialHands": "4"})
        self.assertEqual(facts["decks"], [{"deck_id": 101, "cards": [[2, 1], [1, 13]]}])
        self.assertEqual(facts["planets"][0]["target_hand_type"], [11])

    def test_knowledge_only_mode_does_not_write_facts(self):
        dest, facts_dest = self.tmp / "k.json", self.tmp / "f.json"
        summary = ek.export_cardgame_knowledge(self.db, dest)
        self.assertNotIn("facts_dest", summary)
        self.assertTrue(dest.is_file())
        self.assertFalse(facts_dest.exists())

    def test_missing_table_is_a_clear_error(self):
        conn = sqlite3.connect(self.db)
        conn.execute("DELETE FROM cfg_tables WHERE name = ?", (ek.JOKER_TABLE,))
        conn.commit()
        conn.close()
        with self.assertRaisesRegex(ek.KnowledgeError, "p_balatrojokerstable"):
            ek.export_cardgame_knowledge(self.db, self.tmp / "k.json")


class OfficialFactsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.facts = json.loads(FACTS.read_text(encoding="utf-8"))
        cls.jokers = {j["name"]: j for j in cls.facts["jokers"]}
        cls.tarots = {t["name"]: t for t in cls.facts["tarots"]}
        cls.planets = {p["name"]: p for p in cls.facts["planets"]}
        cls.hands = {h["name"]: h for h in cls.facts["hands"]}

    def test_catalog_counts_and_unique_names(self):
        counts = {k: len(self.facts[k]) for k in ("jokers", "tarots", "planets", "hands", "buffs", "players")}
        self.assertEqual(counts, {"jokers": 72, "tarots": 18, "planets": 9, "hands": 9, "buffs": 8, "players": 6})
        self.assertEqual(len(self.jokers), 72)
        self.assertEqual(len(self.tarots), 18)
        self.assertEqual(len(self.planets), 9)
        self.assertEqual(len(self.hands), 9)
        self.assertEqual(len(self.facts["constants"]), 29)
        self.assertEqual(len(self.facts["rules"]), 21)
        self.assertEqual([d["deck_id"] for d in self.facts["decks"]], [101, 102, 103, 104, 105])
        self.assertEqual(len(self.facts["editions"]), 4)

    def test_prices_and_parameters_keep_official_shape(self):
        for joker in self.facts["jokers"]:
            self.assertEqual(len(joker["buy_prices"]), 5, joker["name"])
            self.assertEqual(len(joker["sell_prices"]), 5, joker["name"])
            self.assertTrue(all(isinstance(x, int) for x in joker["buy_prices"]))
            self.assertTrue(all(isinstance(x, str) for x in joker["params"]))
        for tarot in self.facts["tarots"]:
            self.assertGreater(tarot["buy_price"], 0, tarot["name"])
            self.assertGreaterEqual(tarot["sell_price"], 1, tarot["name"])
        for planet in self.facts["planets"]:
            self.assertEqual(planet["buy_price"], 3, planet["name"])
            self.assertIn(planet["hand"], self.hands)
            self.assertEqual(planet["target_hand_type"], [self.hands[planet["hand"]]["type"]], planet["name"])
            self.assertEqual(
                (planet["growth_chips"], planet["growth_mult"]),
                (self.hands[planet["hand"]]["growth_chips"], self.hands[planet["hand"]]["growth_mult"]),
            )

    def test_shop_weights_only_name_official_jokers(self):
        self.assertTrue(set(market.WEIGHTS) <= set(self.jokers))
        self.assertTrue(set(market.KURATI_WEIGHTS) <= set(self.jokers))
        self.assertTrue(set(market.WEIGHTS) <= set(market.KURATI_WEIGHTS))

    def test_lagers_match_official_planets_and_hand_growth(self):
        self.assertEqual(set(market.LAGER), set(self.planets))
        for name, (hand, chips, mult) in market.LAGER.items():
            self.assertEqual(self.planets[name]["hand"], hand)
            self.assertEqual(self.planets[name]["growth_chips"], chips, name)
            self.assertEqual(self.planets[name]["growth_mult"], mult, name)
            self.assertEqual(self.hands[hand]["growth_chips"], chips, name)
            self.assertEqual(self.hands[hand]["growth_mult"], mult, name)

    def test_reference_descriptions_use_official_names(self):
        official = set(self.jokers) | set(self.tarots)
        self.assertTrue(set(name_check.REF) <= official)
        self.assertIn("强盗", name_check.REF)
        self.assertNotIn("强盜", name_check.REF)

    def test_known_official_text_issues_are_tracked(self):
        issues = {
            (i["table"], i["id"], i["kind"], i["placeholder"]) for i in self.facts["text_issues"]
        }
        self.assertEqual(
            issues,
            {
                (ek.BUFF_TABLE, 7, "non_numeric_param", 0),
                (ek.BUFF_TABLE, 7, "non_numeric_param", 1),
                (ek.BUFF_TABLE, 7, "missing_param", 2),
                (ek.BUFF_TABLE, 7, "missing_param", 3),
                (ek.JOKER_TABLE, 16, "missing_param", 1),
                (ek.JOKER_TABLE, 26, "non_numeric_param", 0),
                (ek.JOKER_TABLE, 35, "non_numeric_param", 0),
                (ek.JOKER_TABLE, 46, "non_numeric_param", 0),
                (ek.TAROT_TABLE, 4, "missing_param", 0),
            },
        )

    def test_constant_facts_are_recorded(self):
        self.assertEqual(
            {k: self.facts["rules"][k] for k in ("InitialHands", "InitialDiscards", "HandLimit",
                                                 "MaxJokerSlots", "InitialMoney", "ShopRefreshCost",
                                                 "ShopRefreshCostAdd")},
            {"InitialHands": "4", "InitialDiscards": "4", "HandLimit": "8",
             "MaxJokerSlots": "5", "InitialMoney": "5", "ShopRefreshCost": "4", "ShopRefreshCostAdd": "1"},
        )
        self.assertEqual(self.facts["constants"]["FoilChips"], "50")

    def test_starting_decks_have_fifty_two_cards_each(self):
        for deck in self.facts["decks"]:
            self.assertEqual(len(deck["cards"]), 52, deck["deck_id"])
            self.assertTrue(all(len(card) == 2 for card in deck["cards"]))


# --------------------------------------------------------------------------- #
# 全量对话知识库（tools.game_kb.conversation_kb / conversation_docs / cli knowledge）
# --------------------------------------------------------------------------- #
def _conversation_fixture(tmp: Path) -> tuple[Path, Path]:
    """在 _synthetic_db 之上补齐对话知识库需要的表、原始界面 JSON 与协议文本。"""
    raw = tmp / "raw"
    db = tmp / "kb.sqlite"
    _synthetic_db(db)
    conn = sqlite3.connect(db)
    try:
        conn.executescript(
            """
            ALTER TABLE cfg_tables ADD COLUMN kind TEXT;
            ALTER TABLE cfg_tables ADD COLUMN schema_sql TEXT;
            ALTER TABLE cfg_tables ADD COLUMN file_id INTEGER;
            ALTER TABLE cfg_tables ADD COLUMN row_count INTEGER;
            ALTER TABLE cfg_tables ADD COLUMN columns_json TEXT;
            UPDATE cfg_tables SET kind = 'table', schema_sql = 'DT_' || id, row_count = 1,
                                  columns_json = '["ID"]';
            CREATE TABLE files(id INTEGER PRIMARY KEY, group_name TEXT, rel_path TEXT,
                               logical_name TEXT, ext TEXT, content_hash TEXT, variant INTEGER,
                               size_bytes INTEGER, width INTEGER, height INTEGER);
            CREATE TABLE text_conflicts(name TEXT NOT NULL, id INTEGER NOT NULL,
                                        variants_json TEXT NOT NULL, PRIMARY KEY(name, id));
            CREATE TABLE scripts(id INTEGER PRIMARY KEY, file_id INTEGER NOT NULL,
                                 logical_name TEXT NOT NULL, source_path TEXT NOT NULL,
                                 n_protos INTEGER NOT NULL, n_instructions INTEGER NOT NULL);
            CREATE TABLE script_protos(id INTEGER PRIMARY KEY, file_id INTEGER NOT NULL,
                                       path TEXT NOT NULL, parent_path TEXT,
                                       line_defined INTEGER NOT NULL, last_line_defined INTEGER NOT NULL,
                                       num_params INTEGER NOT NULL, is_vararg INTEGER NOT NULL,
                                       max_stack INTEGER NOT NULL, n_instructions INTEGER NOT NULL,
                                       code BLOB, locals_json TEXT, upnames_json TEXT);
            CREATE TABLE script_consts(proto_id INTEGER NOT NULL, idx INTEGER NOT NULL,
                                       kind TEXT NOT NULL, text TEXT, num TEXT,
                                       PRIMARY KEY(proto_id, idx));
            CREATE TABLE ui_widgets(file_id INTEGER NOT NULL, logical_name TEXT, parent_name TEXT,
                                    widget_name TEXT, class_path TEXT, type_path TEXT);
            """
        )
        conn.execute(
            "INSERT INTO cfg_tables(id, name, kind, schema_sql, file_id, row_count, columns_json) "
            "VALUES(11, 'p_balatroextratable', 'table', 'DT_Extra', 701, 1, ?)",
            (json.dumps(["ID", "Name"]),),
        )
        conn.execute(
            "INSERT INTO cfg_rows(table_id, row_key, data_json) VALUES(11, '101', ?)",
            (json.dumps({"ID": 101, "Name": "测试行"}, ensure_ascii=False),),
        )
        conn.executemany(
            "INSERT INTO texts(name, id, text, clean, variant_count) VALUES(?,?,?,?,?)",
            [
                ("c_zh", 201, "守财奴：手牌上限<H_Red_30_A>+{0}</>", "守财奴：手牌上限+{0}", 2),
                ("c_task_zh", 301, "任务文本：重啸", "任务文本：重啸", 1),
            ],
        )
        conn.executemany(
            "INSERT INTO text_conflicts(name, id, variants_json) VALUES(?,?,?)",
            [
                ("c_zh", 112, json.dumps({
                    "秘密线索数量加倍，最高{0}": ["92_中文文本/中文文本/c_zh__a_0.json"],
                    "隐藏异文：线索翻倍": ["92_中文文本/中文文本/c_zh__b_0.json"],
                }, ensure_ascii=False)),
                ("c_zh", 201, json.dumps({
                    "守财奴：手牌上限+{0}": ["92_中文文本/中文文本/c_zh__a_0.json"],
                }, ensure_ascii=False)),
            ],
        )
        ui_rel = "01_红藤秘弈/界面与配置/UMG_Test__abc_0.json"
        ui_variant_rel = "01_红藤秘弈/界面与配置/UMG_Test__def_0.json"
        proto_rel = "01_红藤秘弈/协议/test_proto__x_0.proto"
        conn.executemany(
            "INSERT INTO files(id, group_name, rel_path, logical_name, ext, variant, size_bytes, width, height) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            [
                (701, "01_红藤秘弈", ui_rel, "UMG_Test", "json", 0, 500, None, None),
                (702, "01_红藤秘弈", ui_variant_rel, "UMG_Test", "json", 0, 300, None, None),
                (703, "01_红藤秘弈", proto_rel, "test_proto", "proto", 0, 400, None, None),
                (704, "01_红藤秘弈", "01_红藤秘弈/图片/T_Test__x_0.png", "T_Test", "png", 0, 123, 64, 32),
                (705, "01_红藤秘弈", "01_红藤秘弈/图片/T_Other__y_0.png", "T_Other", "png", 0, 456, 16, 16),
            ],
        )
        conn.executemany(
            "INSERT INTO scripts(id, file_id, logical_name, source_path, n_protos, n_instructions) "
            "VALUES(?,?,?,?,?,?)",
            [
                (1, 1, "lc_Demo", "01_红藤秘弈/脚本/lc_Demo__small_0.luac", 1, 1),
                (2, 2, "lc_Demo", "01_红藤秘弈/脚本/lc_Demo__big_0.luac", 2, 5),
                (3, 3, "lc_Solo", "01_红藤秘弈/脚本/lc_Solo__x_0.luac", 1, 1),
            ],
        )
        conn.executemany(
            "INSERT INTO script_protos(id, file_id, path, parent_path, line_defined, last_line_defined, "
            "num_params, is_vararg, max_stack, n_instructions, code, locals_json, upnames_json) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                (1, 2, "0", "", 0, 0, 0, 0, 2, 3, struct.pack("<3I", 0, 0, 0), "[]", "[]"),
                (2, 2, "0.0", "0", 10, 16, 2, 1, 4, 2, struct.pack("<2I", 0, 0), '["x"]', '["_G"]'),
                (3, 3, "0", "", 0, 0, 0, 0, 2, 1, struct.pack("<I", 0), "[]", "[]"),
            ],
        )
        conn.executemany(
            "INSERT INTO script_consts(proto_id, idx, kind, text, num) VALUES(?,?,?,?,?)",
            [
                (1, 1, "str", "可用次数", None),
                (2, 1, "str", "重啸", None),
                (2, 2, "int", None, "42"),
                (2, 3, "str", "RefreshStronger", None),
                (3, 1, "str", "SoloConst", None),
            ],
        )
        conn.executemany(
            "INSERT INTO ui_widgets(file_id, logical_name, parent_name, widget_name, class_path, type_path) "
            "VALUES(?,?,?,?,?,?)",
            [
                (701, "UMG_Test", None, "Btn_OK", "/Script/UMG.Button", None),
                (701, "UMG_Test", None, "Txt_Title", "/Script/UMG.TextBlock", None),
            ],
        )
        conn.commit()
    finally:
        conn.close()
    (raw / ui_rel).parent.mkdir(parents=True)
    umg = {
        "widgetBlueprintPath": "/Game/UI/UMG_Test",
        "lastCompiledAtUtc": "2026-01-01T00:00:00Z",
        "extensions": [
            {"type": "SP.UserWidgetParser", "data": {
                "Widgets": [
                    {"Name": "Btn_OK", "ClassPath": "/Script/UMG.Button",
                     "Interests": [{"Property": "Visibility"}]},
                    {"Name": "Txt_Title", "ClassPath": "/Script/UMG.TextBlock"},
                ],
                "ChildUserWidgets": [
                    {"VariableName": "SubPanel", "GenericClassPath": "/Game/UI/Sub", "TypePath": "SubWidget"},
                ],
            }},
            {"type": "SP.UINavigationParser", "data": {}},
        ],
    }
    (raw / ui_rel).write_text(json.dumps(umg, ensure_ascii=False), encoding="utf-8")
    (raw / proto_rel).parent.mkdir(parents=True)
    proto_text = (
        'syntax = "proto3";\n'
        "package msg;\n"
        "// 顶层注释\n"
        "\n"
        "message Outer {\n"
        "    uint32 id = 1; // 编号\n"
        "    // 注释里的花括号 } 不应干扰配对\n"
        "    message Inner {\n"
        "        string name = 2;\n"
        "    }\n"
        "    repeated string tags = 3;\n"
        "}\n"
        "\n"
        "// 枚举说明\n"
        "enum Kind {\n"
        "    KIND_NONE = 0;\n"
        "}\n"
    )
    (raw / proto_rel).write_text(proto_text, encoding="utf-8")
    return db, raw


def _full_conversation_fixture(tmp: Path) -> tuple[Path, Path]:
    """在旧 fixture 上补一份 scope=all 与非红藤目录的最小全量样本。"""
    db, raw = _conversation_fixture(tmp)
    ui_rel = "06_战斗与技能/界面与配置/UMG_Battle__x_0.json"
    cfg_rel = "06_战斗与技能/配置表/技能配置__x_0.json"
    png_rel = "08_角色与队伍/图片/角色立绘__x_0.png"
    conn = sqlite3.connect(db)
    try:
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('scope', 'all')")
        conn.executemany(
            "INSERT INTO files(id, group_name, rel_path, logical_name, ext, variant, size_bytes, width, height) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            [
                (706, "06_战斗与技能", cfg_rel, "技能配置", "json", 0, 120, None, None),
                (707, "06_战斗与技能", ui_rel, "UMG_Battle", "json", 0, 200, None, None),
                (708, "08_角色与队伍", png_rel, "角色立绘", "png", 0, 4, 1280, 720),
            ],
        )
        conn.execute(
            "INSERT INTO scripts(id, file_id, logical_name, source_path, n_protos, n_instructions) "
            "VALUES(4, 4, 'BattleScript', '06_战斗与技能/脚本/BattleScript__x_0.luac', 1, 2)"
        )
        conn.execute(
            "INSERT INTO script_protos(id, file_id, path, parent_path, line_defined, last_line_defined, "
            "num_params, is_vararg, max_stack, n_instructions, code, locals_json, upnames_json) "
            "VALUES(4, 4, '0', '', 0, 0, 0, 0, 2, 2, ?, '[]', '[]')",
            (struct.pack("<2I", 0, 0),),
        )
        conn.execute(
            "INSERT INTO script_consts(proto_id, idx, kind, text, num) VALUES(4, 1, 'str', 'BattleConst', NULL)"
        )
        conn.commit()
    finally:
        conn.close()
    (raw / cfg_rel).parent.mkdir(parents=True)
    (raw / cfg_rel).write_text(
        json.dumps({"Rows": {"1": {"ID": 1, "Name": "火焰斩", "Desc": "造成 12 点伤害"}}}, ensure_ascii=False),
        encoding="utf-8",
    )
    (raw / ui_rel).parent.mkdir(parents=True)
    (raw / ui_rel).write_text(
        json.dumps({
            "widgetBlueprintPath": "/Game/UI/UMG_Battle",
            "extensions": [{"type": "SP.UserWidgetParser", "data": {"Widgets": [
                {"Name": "Btn_Attack", "ClassPath": "/Script/UMG.Button"}
            ]}}],
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    (raw / png_rel).parent.mkdir(parents=True)
    (raw / png_rel).write_bytes(b"\x89PNG")
    return db, raw


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = kb_cli.main(argv)
    return code, out.getvalue(), err.getvalue()


def _hotel_fixture(tmp: Path) -> Path:
    """在 <tmp>/supplements 下生成一份最小的《希尔伯特旅馆》资料库。"""
    root = tmp / "supplements" / f"{hs.HOTEL_DIR_PREFIX}_20261224"
    root.mkdir(parents=True)
    tip_a = "每日限定 <H_Yellow_30_A>特惠</>商品"
    data: dict[str, tuple[list[str], list[list[str]]]] = {
        "00_素材索引.csv": (
            ["类型", "原资料相对路径", "内层路径", "字节数", "说明"],
            [
                ["png", "07_原始配置与素材/通用/Test__0.png", "Test", "3", "测试图片"],
                ["json", "07_原始配置与素材/配置/a.json", "a", "2", "测试配置"],
            ],
        ),
        "01_催化剂/01_全部催化剂_269条.csv": (
            ["卡片ID", "名称", "简介", "效果", "Format"],
            [
                ["1001", "发烟硫", "<H_Red_30_A>旧版简介</>", "造成 {0} 点伤害", "F1"],
                ["1002", "同名催化剂", "同名但不同 ID", "获得 {0} 点护盾", "F2"],
            ],
        ),
        "01_催化剂/02_卡池直接引用_78条.csv": (
            ["卡片ID", "名称", "卡池"], [["1001", "发烟硫", "卡池A"]],
        ),
        "01_催化剂/03_等级参数原始表.csv": (
            ["Key", "ID", "GemID", "Index", "F", "Value"],
            [["1", "1001", "9001", "0", "F1", "10"]],
        ),
        "01_催化剂/04_重塑熔铸来源关系.csv": (
            ["卡片ID", "名称", "来源"], [["1001", "发烟硫", "重塑"]],
        ),
        "01_催化剂/05_卡池原始映射.csv": (
            ["Key", "ID", "GroupID", "GemID", "Weight"],
            [["1", "1001", "G1", "9001", "100"]],
        ),
        "02_随机事件及对白/01_事件目录.csv": (
            ["事件ID", "名称", "摘要"], [["3001", "地狱厨神", "测试事件"]],
        ),
        "02_随机事件及对白/02_事件选项与结果对白.csv": (
            ["选项ID", "事件名称", "选项", "结果摘要"],
            [
                ["2001", "地狱厨神", "拿走奖励", "获得金币"],
                ["2002", "地狱厨神", "离开", "无事发生"],
            ],
        ),
        "02_随机事件及对白/03_事件节点关系.csv": (
            ["节点ID", "事件名称", "节点类型", "下一节点"],
            [["4001", "地狱厨神", "事件", "4002"]],
        ),
        "02_随机事件及对白/04_完整对白.csv": (
            ["对白ID", "说话者", "文本"], [["5001", "厨神", "来一份特惠套餐？"]],
        ),
        "03_礼宾卡/01_礼宾卡名称效果.csv": (
            ["礼宾卡ID", "名称", "效果"], [["6001", "门童", "开局获得金币"]],
        ),
        "04_纪念品/01_纪念品名称效果.csv": (
            ["纪念品ID", "名称", "效果"], [["7001", "钥匙扣", "打开一扇门"]],
        ),
        "05_旅馆层级房间路线/01_层级入口和难度.csv": (
            ["入口ID", "层级", "难度", "房间数"], [["10101", "1", "普通", "8"]],
        ),
        "05_旅馆层级房间路线/02_分步奖励和怪物.csv": (
            ["入口ID", "步数", "层级", "难度", "奖励", "怪物"],
            [
                ["10101", "1", "1", "普通", "金币", "史莱姆"],
                ["10101", "2", "1", "普通", "宝箱", "Boss"],
            ],
        ),
        "06_商店奖励和会员特权/01_商品原始价格与候选名称.csv": (
            ["商品ID", "商店类型", "组", "价格", "候选名称"],
            [["8001", "旅馆商店", "1", "10", "特惠礼包"]],
        ),
        "06_商店奖励和会员特权/02_会员特权节点.csv": (
            ["节点ID", "名称", "效果"], [["9001", "会员一级", "额外奖励"]],
        ),
        "08_玩法中文文本/旅馆相关中文文本.csv": (
            ["Key", "ID", "TransInfo"],
            [
                ["TIP_A", "TIP_A", json.dumps(tip_a, ensure_ascii=False)],
                ["TIP_B", "TIP_B", json.dumps("第二段\n文本", ensure_ascii=False)],
            ],
        ),
    }
    expected = {spec.rel_path for spec in hs._DATASETS}
    assert set(data) == expected, (expected - set(data), set(data) - expected)
    for spec in hs._DATASETS:
        header, rows = data[spec.rel_path]
        path = root / spec.rel_path
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(header)
            writer.writerows(rows)
    (root / "00_阅读我.txt").write_text(
        "旅馆资料说明\r\n原始素材仅供参考\r\n", encoding="utf-8", newline=""
    )
    catalyst_readme = root / "01_催化剂" / "README.txt"
    catalyst_readme.write_text(
        "催化剂说明：同名不同 ID 不合并。\r\n", encoding="utf-8", newline=""
    )
    raw_png = root / "07_原始配置与素材" / "通用" / "Test__0.png"
    raw_png.parent.mkdir(parents=True)
    raw_png.write_bytes(b"png")
    (root / ".source.json").write_text(json.dumps({
        "archive": "希尔伯特旅馆_完整资料库_20261224.zip",
        "archive_sha256": "a" * 64,
        "files": 3,
    }, ensure_ascii=False), encoding="utf-8")
    return root


class ConversationTokenizeTests(unittest.TestCase):
    def test_cjk_is_split_into_adjacent_bigrams(self):
        self.assertEqual(ck.tokenize("守财奴"), ["守财", "财奴"])
        self.assertEqual(ck.tokenize("提升成对等级"), ["提升", "升成", "成对", "对等", "等级"])
        self.assertEqual(ck.tokenize("单"), ["单"])
        self.assertEqual(ck.tokenize(""), [])

    def test_ascii_words_are_lowercased_and_split_on_underscore_and_camel_case(self):
        self.assertEqual(ck.tokenize("GetUserName"), ["get", "user", "name"])
        tokens = ck.tokenize("lc_B_T_HermitTarot")
        for token in ("lc", "b", "t", "hermit", "tarot"):
            self.assertIn(token, tokens)
        self.assertEqual(ck.tokenize("HP_100"), ["hp", "100"])

    def test_mixed_text_keeps_both_kinds_of_tokens(self):
        tokens = ck.tokenize("手牌上限+{0}，RefreshStronger")
        self.assertIn("手牌", tokens)
        self.assertIn("refresh", tokens)
        self.assertIn("stronger", tokens)


class ConversationBuildTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.db, self.raw = _conversation_fixture(self.tmp)
        self.db_sha = _sha256(self.db)
        self.out = self.tmp / "knowledge"
        self.result = ck.build_conversation_kb(self.db, self.out)
        self.tg = ck.tokenize

    def tearDown(self):
        self._tmp.cleanup()

    def test_build_writes_chunks_index_docs_and_disasm(self):
        r = self.result
        self.assertEqual(r["schema"], ck.SCHEMA)
        self.assertEqual(Path(r["out"]), self.out)
        self.assertEqual(r["coverage"], {
            "text_rows": 6, "text_conflicts": 2, "conflict_variants": 3, "cfg_tables": 11,
            "cfg_rows": 14, "cfg_row_chunks": 1, "scripts_files": 3, "scripts_canonical": 2,
            "script_protos": 3, "ui_screens": 1, "ui_widgets": 2, "protocol_files": 1,
            "protocol_definitions": 2, "assets_png": 2,
        })
        categories = r["stats"]["categories"]
        self.assertEqual(categories, {
            "cardgame": 26, "text": 6, "text-conflict": 3, "script": 5,
            "ui": 1, "protocol": 3, "assets": 1, "overview": 1,
        })
        self.assertEqual(r["stats"]["chunks"], 46)
        self.assertEqual(r["stats"]["disasm_files"], 2)
        for name in ("index.sqlite", "chunks.jsonl", "manifest.json", "README.md", "docs/00-概览.md"):
            self.assertTrue((self.out / name).is_file(), name)
        for name in (
            "docs/cardgame/小丑.md", "docs/cardgame/tables.md", "docs/texts/_index.md",
            "docs/texts/_conflicts.md", "docs/scripts/lc_Demo.md", "docs/scripts/_index.md",
            "docs/ui/UMG_Test.md", "docs/ui/_index.md", "docs/protocol/test_proto.md",
            "docs/protocol/_index.md", "docs/assets/png_catalog.md",
            "disasm/lc_Demo.txt", "disasm/lc_Solo.txt",
        ):
            self.assertTrue((self.out / name).is_file(), name)
        lines = (self.out / "chunks.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 46)
        first = json.loads(lines[0])
        self.assertEqual({"id", "category", "subcategory", "title", "source", "content", "meta"}, set(first))
        manifest = json.loads((self.out / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["source"]["zip_sha256"], "deadbeef")
        self.assertEqual(manifest["source"]["version"], "版本_test")
        self.assertEqual(manifest["stats"]["chunks"], 46)
        self.assertEqual(manifest["coverage"], r["coverage"])
        self.assertEqual(self.db_sha, _sha256(self.db))

    def test_cardgame_chunks_cover_every_table_and_row(self):
        get = lambda cid: ck.get_chunk(self.out / "index.sqlite", cid)
        joker = get("cardgame/jokers/1")
        self.assertIn("名称: 霜冠", joker["content"])
        self.assertEqual(joker["category"], "cardgame")
        self.assertEqual(joker["subcategory"], "小丑")
        self.assertIn("雪花传闻计分时+3可信度", joker["content"])
        self.assertEqual(get("cardgame/decks/101")["meta"], {"deck_id": 101})
        self.assertIn("suit=2 point=1", get("cardgame/decks/101")["content"])
        self.assertIn("行键: 101", get("cardgame/table-rows/p_balatroextratable/101")["content"])
        self.assertIn("测试行", get("cardgame/table-rows/p_balatroextratable/101")["title"])
        self.assertIn("已按条目整理为独立分块", get("cardgame/tables/p_balatrotarotstable")["content"])
        self.assertIn("每行另有独立分块", get("cardgame/tables/p_balatroextratable")["content"])
        self.assertIsNotNone(get("cardgame/text-issues/1"))

    def test_text_and_conflict_chunks_keep_variants_and_sources(self):
        index = self.out / "index.sqlite"
        text = ck.get_chunk(index, "text/c_zh/201")
        self.assertEqual(text["content"], "守财奴：手牌上限+{0}")
        self.assertEqual(text["meta"]["conflicts"], 1)
        conflict = ck.get_chunk(index, "text-conflict/c_zh/112/2")
        self.assertEqual(conflict["category"], "text-conflict")
        self.assertIn("隐藏异文：线索翻倍", conflict["content"])
        self.assertIn("- 92_中文文本/中文文本/c_zh__b_0.json", conflict["content"])
        self.assertEqual(conflict["source"], "92_中文文本/中文文本/c_zh__b_0.json")
        self.assertEqual(conflict["meta"]["variant_index"], 2)
        self.assertEqual(ck.get_chunk(index, "text/c_task_zh/301")["subcategory"], "c_task_zh")

    def test_script_chunks_pick_canonical_file_and_disassemble(self):
        index = self.out / "index.sqlite"
        module = ck.get_chunk(index, "script/lc_Demo")
        self.assertEqual(module["meta"]["instructions"], 5)
        self.assertEqual(module["meta"]["variants"], ["01_红藤秘弈/脚本/lc_Demo__small_0.luac"])
        self.assertIn("变体数: 2", module["content"])
        self.assertIn("可用次数", module["content"])
        proto = ck.get_chunk(index, "script/lc_Demo/0.0")
        self.assertIn('"重啸"', proto["content"])
        self.assertIn("RefreshStronger", proto["content"])
        self.assertIn("42", proto["content"])
        self.assertIn("变长参数: 是", proto["content"])
        disasm = (self.out / "disasm" / "lc_Demo.txt").read_text(encoding="utf-8")
        self.assertIn("# lc_Demo proto=0.0", disasm)
        self.assertIn("instructions (2):", disasm)
        self.assertIn('K[1] str "重啸"', disasm)
        self.assertTrue((self.out / "disasm" / "lc_Solo.txt").is_file())
        self.assertFalse((self.out / "disasm" / "lc_Demo__small.txt").exists())

    def test_ui_protocol_assets_and_overview_chunks(self):
        index = self.out / "index.sqlite"
        ui = ck.get_chunk(index, "ui/UMG_Test")
        self.assertEqual(ui["meta"]["widgets"], 2)
        self.assertEqual(ui["meta"]["children"], 1)
        self.assertEqual(ui["meta"]["variant_count"], 2)
        self.assertIn("Btn_OK: /Script/UMG.Button  [绑定: Visibility]", ui["content"])
        self.assertIn("SubPanel: /Game/UI/Sub (SubWidget)", ui["content"])
        self.assertIn("SP.UINavigationParser", ui["content"])

        header = ck.get_chunk(index, "protocol/test_proto")
        self.assertEqual(header["subcategory"], "header")
        self.assertIn("定义清单(2):", header["content"])
        self.assertNotIn("message Inner", header["content"])
        self.assertNotIn("KIND_NONE", header["content"])
        outer = ck.get_chunk(index, "protocol/test_proto/Outer")
        self.assertIn("message Inner", outer["content"])
        self.assertIn("注释里的花括号 } 不应干扰配对", outer["content"])
        self.assertNotIn("KIND_NONE", outer["content"])
        kind = ck.get_chunk(index, "protocol/test_proto/Kind")
        self.assertIn("KIND_NONE = 0;", kind["content"])
        self.assertEqual(kind["meta"]["kind"], "enum")

        assets = ck.get_chunk(index, "assets/png/1")
        self.assertIn("T_Test | 64x32 | 123 | 01_红藤秘弈/图片/T_Test__x_0.png", assets["content"])
        self.assertIn("T_Other | 16x16 | 456 |", assets["content"])
        overview = ck.get_chunk(index, "overview/pack")
        self.assertEqual(overview["category"], "overview")
        self.assertIn("检索", overview["content"])

    def test_markdown_docs_are_readable_aggregations(self):
        jokers = (self.out / "docs" / "cardgame" / "小丑.md").read_text(encoding="utf-8")
        self.assertTrue(jokers.startswith("# 卡牌数据 · 小丑\n"))
        self.assertIn("## 小丑 霜冠", jokers)
        self.assertIn("分块 `cardgame/jokers/1`", jokers)
        conflicts = (self.out / "docs" / "texts" / "_conflicts.md").read_text(encoding="utf-8")
        self.assertIn("## c_zh#112", conflicts)
        self.assertIn("### 变体 2", conflicts)
        scripts = (self.out / "docs" / "scripts" / "lc_Demo.md").read_text(encoding="utf-8")
        self.assertIn("## 原型 0.0", scripts)
        self.assertTrue((self.out / "docs" / "scripts" / "lc_Demo.md").is_file())
        readme = (self.out / "README.md").read_text(encoding="utf-8")
        self.assertIn("knowledge search", readme)
        self.assertIn("deadbeef", readme)

    def test_default_output_and_raw_dir_resolution(self):
        renamed = self.tmp / "renamed.sqlite"
        self.db.rename(renamed)
        result = ck.build_conversation_kb(renamed)
        self.assertEqual(Path(result["out"]), self.tmp / "knowledge")
        # 未传 raw_dir 时默认使用 <db 所在目录>/raw
        self.assertTrue((self.out / "docs" / "ui" / "UMG_Test.md").is_file())

    def test_missing_raw_dir_or_file_is_a_clear_error(self):
        other = tempfile.TemporaryDirectory()
        try:
            tmp = Path(other.name)
            db, raw = _conversation_fixture(tmp)
            (raw / "01_红藤秘弈" / "协议" / "test_proto__x_0.proto").unlink()
            with self.assertRaisesRegex(FileNotFoundError, "原始解包文件缺失"):
                ck.build_conversation_kb(db, tmp / "knowledge")
            self.assertFalse((tmp / "knowledge").exists())
            self.assertFalse((tmp / "knowledge.tmp").exists())
        finally:
            other.cleanup()
        with self.assertRaises(FileNotFoundError):
            ck.build_conversation_kb(self.tmp / "nope.sqlite", self.tmp / "k2")


class ExtractionScopeTests(unittest.TestCase):
    def test_default_extracts_all_groups_and_selected_is_opt_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / "pack.zip"
            entries = {
                "版本_test/01_红藤秘弈/文本/a.txt": "a",
                "版本_test/06_战斗与技能/配置表/b.json": "{}",
                "版本_test/08_角色与队伍/图片/c.png": "png",
                "版本_test/13_剧情与对话/配置表/d.csv": "id",
            }
            with zipfile.ZipFile(archive, "w") as zf:
                for name, text in entries.items():
                    zf.writestr(name, text)

            out, manifest = gb.ensure_extracted(archive, root / "all")
            self.assertEqual(manifest["scope"], "all")
            self.assertEqual(manifest["total_files"], 4)
            self.assertEqual(manifest["group_counts"], {
                "01_红藤秘弈": 1, "06_战斗与技能": 1, "08_角色与队伍": 1, "13_剧情与对话": 1,
            })
            for name in entries:
                self.assertTrue((out / "raw" / name.split("/", 1)[1]).is_file())

            out, manifest = gb.ensure_extracted(archive, root / "selected", groups=gb.GROUPS)
            self.assertEqual(manifest["scope"], "selected")
            self.assertEqual(manifest["total_files"], 1)
            self.assertTrue((out / "raw" / "01_红藤秘弈/文本/a.txt").is_file())
            self.assertFalse((out / "raw" / "06_战斗与技能").exists())


class FullConversationBuildTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.db, self.raw = _full_conversation_fixture(self.tmp)
        self.out = self.tmp / "knowledge"
        with mock.patch.object(ck, "_SOURCE_CHUNK_CHARS", 40):
            self.result = ck.build_conversation_kb(self.db, self.out)
        self.index = self.out / "index.sqlite"

    def tearDown(self):
        self._tmp.cleanup()

    def test_full_scope_indexes_files_images_sources_scripts_and_ui(self):
        coverage = self.result["coverage"]
        self.assertEqual(coverage["resource_files"], 8)
        self.assertEqual(coverage["image_chunks"], 3)
        self.assertEqual(coverage["source_files"], 1)
        self.assertGreater(coverage["source_chunks"], 1)
        self.assertEqual(coverage["scripts_files"], 4)
        self.assertEqual(coverage["ui_screens"], 2)

        image = ck.get_chunk(self.index, "image/08_角色与队伍/图片/角色立绘__x_0.png")
        self.assertIsNotNone(image)
        self.assertTrue(image["meta"]["template_candidate"])
        self.assertIn("1280x720", image["content"])
        self.assertEqual(Path(image["meta"]["raw_path"]), (self.raw / "08_角色与队伍/图片/角色立绘__x_0.png").resolve())
        self.assertTrue(Path(image["meta"]["raw_path"]).is_file())

        file_chunk = ck.get_chunk(self.index, "file/06_战斗与技能/界面与配置/UMG_Battle__x_0.json")
        self.assertIsNotNone(file_chunk)
        self.assertEqual(file_chunk["meta"]["group_name"], "06_战斗与技能")

        hits = ck.search_knowledge(self.index, "火焰斩", category="source", all_terms=True)
        self.assertEqual(hits[0]["id"], "source/06_战斗与技能/配置表/技能配置__x_0.json/1")
        self.assertTrue(Path(hits[0]["meta"]["raw_path"]).is_file())
        second = ck.get_chunk(self.index, "source/06_战斗与技能/配置表/技能配置__x_0.json/2")
        self.assertIsNotNone(second)
        self.assertEqual(second["meta"]["chunks"], coverage["source_chunks"])

        script = ck.get_chunk(self.index, "script/06_战斗与技能/BattleScript")
        self.assertEqual(script["meta"]["group"], "06_战斗与技能")
        self.assertIn("BattleConst", script["content"])
        self.assertTrue((self.out / "disasm" / "06_战斗与技能__BattleScript.txt").is_file())
        ui = ck.get_chunk(self.index, "ui/06_战斗与技能/UMG_Battle")
        self.assertEqual(ui["meta"]["widgets"], 1)

        templates = (self.out / "docs" / "resources" / "image_templates.md").read_text(encoding="utf-8")
        self.assertIn("角色立绘__x_0.png", templates)
        self.assertIn("1280x720", templates)


class ConversationSearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.tmp = Path(cls._tmp.name)
        cls.db, cls.raw = _conversation_fixture(cls.tmp)
        cls.out = cls.tmp / "knowledge"
        cls.result = ck.build_conversation_kb(cls.db, cls.out)
        cls.index = cls.out / "index.sqlite"

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_chinese_phrase_hits_title_or_body(self):
        results = ck.search_knowledge(self.index, "雪花传闻", category="cardgame", all_terms=True)
        self.assertEqual([r["id"] for r in results], ["cardgame/jokers/1"])
        self.assertIn("雪花传闻", results[0]["content"])
        self.assertIn("雪花", results[0]["snippet"])
        self.assertEqual(results[0]["category"], "cardgame")
        # 默认 OR：共享“传闻”二元组的其他条目也会命中
        ids = [r["id"] for r in ck.search_knowledge(self.index, "雪花传闻", category="cardgame", limit=10)]
        self.assertIn("cardgame/jokers/1", ids)
        self.assertGreater(len(ids), 1)

    def test_chinese_bigram_or_and_semantics(self):
        ids = [r["id"] for r in ck.search_knowledge(self.index, "隐藏异文线索翻倍", limit=10)]
        self.assertIn("text-conflict/c_zh/112/2", ids)
        # 默认 OR：只共享部分二元组也能命中；--all 要求全部词都出现
        results = ck.search_knowledge(self.index, "成对等级 线索", all_terms=True, limit=10)
        self.assertEqual(results, [])
        results = ck.search_knowledge(self.index, "成对等级", all_terms=True, category="text", limit=10)
        self.assertEqual([r["id"] for r in results], ["text/c_zh/113"])

    def test_english_words_and_camel_case_constants(self):
        ids = [r["id"] for r in ck.search_knowledge(self.index, "RefreshStronger")]
        self.assertIn("script/lc_Demo/0.0", ids)
        ids = [r["id"] for r in ck.search_knowledge(self.index, "UMG_Test", category="ui")]
        self.assertEqual(ids, ["ui/UMG_Test"])
        ids = [r["id"] for r in ck.search_knowledge(self.index, "lc_demo", category="script")]
        self.assertTrue(any(i.startswith("script/lc_Demo") for i in ids))

    def test_single_character_and_substring_fallback_use_like(self):
        results = ck.search_knowledge(self.index, "奴")
        self.assertIn("text/c_zh/201", [r["id"] for r in results])
        self.assertTrue(all(r["score"] == 0.0 for r in results))
        results = ck.search_knowledge(self.index, "成对等级", substring=True, category="text")
        self.assertEqual([r["id"] for r in results], ["text/c_zh/113"])
        results = ck.search_knowledge(self.index, "ZZZ不存在的词组", substring=True)
        self.assertEqual(results, [])

    def test_filters_topic_category_and_limit(self):
        results = ck.search_knowledge(self.index, "线索", category="text", limit=10)
        self.assertTrue(results)
        self.assertTrue(all(r["category"] == "text" for r in results))
        results = ck.search_knowledge(self.index, "成对等级", topic="c_zh", limit=10)
        self.assertIn("text/c_zh/113", [r["id"] for r in results])
        self.assertEqual(ck.search_knowledge(self.index, "成对等级", topic="c_task_zh"), [])
        results = ck.search_knowledge(self.index, "线索", limit=1)
        self.assertEqual(len(results), 1)
        self.assertEqual(ck.search_knowledge(self.index, "zzzqqqxyz"), [])

    def test_get_outline_and_stats(self):
        chunk = ck.get_chunk(self.index, "cardgame/jokers/1")
        self.assertEqual(chunk["id"], "cardgame/jokers/1")
        self.assertEqual(chunk["meta"], {"id": 1})
        self.assertIsNone(ck.get_chunk(self.index, "nope/none"))
        outline = ck.outline_knowledge(self.index)
        stats = ck.stats_knowledge(self.index)
        self.assertEqual(outline["total"], 46)
        self.assertEqual(stats["total"], 46)
        self.assertEqual(outline["categories"], stats["categories"])
        self.assertEqual(stats["manifest"]["source"]["version"], "版本_test")
        self.assertEqual(outline["categories"]["protocol"], {"header": 1, "message": 1, "enum": 1})
        self.assertEqual(outline["categories"]["cardgame"]["小丑"], 2)
        self.assertEqual(outline["categories"]["cardgame"]["配置表"], 11)

    def test_empty_query_and_missing_index_are_reported(self):
        with self.assertRaisesRegex(ValueError, "查询词不能为空"):
            ck.search_knowledge(self.index, "   ")
        with self.assertRaisesRegex(FileNotFoundError, "对话知识库索引不存在"):
            ck.search_knowledge(self.tmp / "missing" / "index.sqlite", "霜冠")

    def test_queries_do_not_modify_index_or_kb(self):
        before_index, before_db = _sha256(self.index), _sha256(self.db)
        ck.search_knowledge(self.index, "霜冠")
        ck.get_chunk(self.index, "ui/UMG_Test")
        ck.outline_knowledge(self.index)
        conn = sqlite3.connect(f"{self.index.resolve().as_uri()}?mode=ro", uri=True)
        try:
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute("INSERT INTO chunks(id, category, subcategory, title, source, content, meta_json) "
                             "VALUES('x','x','x','x','x','x','{}')")
        finally:
            conn.close()
        self.assertEqual(before_index, _sha256(self.index))
        self.assertEqual(before_db, _sha256(self.db))


class KnowledgeCliTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.tmp = Path(cls._tmp.name)
        cls.db, cls.raw = _conversation_fixture(cls.tmp)
        cls.out = cls.tmp / "knowledge"
        ck.build_conversation_kb(cls.db, cls.out)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_search_json_and_human_output(self):
        code, out, err = _run_cli(["knowledge", "search", "--db", str(self.db), "雪花传闻", "--json"])
        self.assertEqual((code, err), (0, ""))
        data = json.loads(out)
        self.assertEqual(data[0]["id"], "cardgame/jokers/1")
        self.assertIn("雪花传闻", data[0]["content"])
        code, out, err = _run_cli(["knowledge", "search", "--db", str(self.db), "霜冠", "--limit", "2"])
        self.assertEqual(code, 0)
        self.assertIn("命中", out)
        self.assertIn("cardgame/jokers/1", out)
        self.assertIn("id=", out)

    def test_get_outline_and_stats(self):
        code, out, _ = _run_cli(["knowledge", "get", "--db", str(self.db), "cardgame/jokers/1"])
        self.assertEqual(code, 0)
        self.assertIn("名称: 霜冠", out)
        self.assertIn("分块 cardgame/jokers/1", out)
        code, out, _ = _run_cli(["knowledge", "get", "--db", str(self.db), "cardgame/jokers/1", "--json"])
        self.assertEqual(json.loads(out)["id"], "cardgame/jokers/1")
        code, out, _ = _run_cli(["knowledge", "outline", "--db", str(self.db)])
        self.assertEqual(code, 0)
        self.assertIn("对话知识库共 46 个分块", out)
        self.assertIn("[protocol] 3", out)
        code, out, _ = _run_cli(["knowledge", "stats", "--db", str(self.db)])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["total"], 46)

    def test_explicit_index_and_errors(self):
        code, out, _ = _run_cli([
            "knowledge", "search", "--index", str(self.out / "index.sqlite"), "霜冠", "--json",
        ])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)[0]["id"], "cardgame/jokers/1")
        code, out, _ = _run_cli(["knowledge", "search", "--db", str(self.db), "zzzqqqxyz"])
        self.assertEqual(code, 1)
        self.assertIn("未找到", out)
        code, out, _ = _run_cli(["knowledge", "get", "--db", str(self.db), "nope"])
        self.assertEqual(code, 1)
        self.assertIn("未找到分块 nope", out)
        code, out, err = _run_cli(["knowledge", "search", "--db", str(self.db), ""])
        self.assertEqual(code, 1)
        self.assertIn("查询词不能为空", err)

        other = self.tmp / "other" / "kb.sqlite"
        other.parent.mkdir()
        other.write_bytes(self.db.read_bytes())
        code, out, err = _run_cli(["knowledge", "outline", "--db", str(other)])
        self.assertEqual(code, 1)
        self.assertIn("对话知识库索引不存在", err)

    def test_cli_build_uses_default_output_and_reports_json(self):
        other_tmp = tempfile.TemporaryDirectory()
        try:
            tmp = Path(other_tmp.name)
            db, _raw = _conversation_fixture(tmp)
            code, out, err = _run_cli(["knowledge", "build", "--db", str(db)])
            self.assertEqual((code, err), (0, ""))
            result = json.loads(out)
            self.assertEqual(Path(result["out"]), tmp / "knowledge")
            self.assertEqual(result["stats"]["chunks"], 46)
            self.assertTrue((tmp / "knowledge" / "index.sqlite").is_file())
        finally:
            other_tmp.cleanup()


class HotelSupplementTests(unittest.TestCase):
    BASE_COVERAGE = {
        "text_rows": 6, "text_conflicts": 2, "conflict_variants": 3, "cfg_tables": 11,
        "cfg_rows": 14, "cfg_row_chunks": 1, "scripts_files": 3, "scripts_canonical": 2,
        "script_protos": 3, "ui_screens": 1, "ui_widgets": 2, "protocol_files": 1,
        "protocol_definitions": 2, "assets_png": 2,
    }

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.db, self.raw = _conversation_fixture(self.tmp)
        self.root = _hotel_fixture(self.tmp)
        self.out = self.tmp / "knowledge"
        self.result = ck.build_conversation_kb(self.db, self.out)
        self.index = self.out / "index.sqlite"

    def tearDown(self):
        self._tmp.cleanup()

    def test_build_indexes_every_csv_row_and_info_doc(self):
        r = self.result
        self.assertEqual(r["coverage"], {
            **self.BASE_COVERAGE,
            "hotel_chunks": 24, "hotel_csv_rows": 22, "hotel_info_docs": 2,
        })
        self.assertEqual(r["stats"]["categories"], {
            "cardgame": 26, "text": 6, "text-conflict": 3, "script": 5,
            "ui": 1, "protocol": 3, "assets": 1, "hotel": 24, "overview": 1,
        })
        self.assertEqual(r["stats"]["chunks"], 70)
        lines = (self.out / "chunks.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 70)
        self.assertEqual(sum(1 for line in lines if json.loads(line)["category"] == "hotel"), 24)
        manifest = json.loads((self.out / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["stats"]["chunks"], 70)
        self.assertEqual(manifest["coverage"], r["coverage"])
        self.assertEqual(manifest["supplements"], [{
            "name": self.root.name,
            "chunks": 24,
            "rows": 22,
            "info_docs": 2,
            "archive": "希尔伯特旅馆_完整资料库_20261224.zip",
            "archive_sha256": "a" * 64,
            "archive_files": 3,
        }])
        self.assertFalse(any(self.out.rglob("*.png")))

    def test_rows_keep_primary_keys_raw_fields_and_cleaned_display(self):
        catalyst = ck.get_chunk(self.index, "hotel/catalyst/1001")
        self.assertEqual(catalyst["category"], "hotel")
        self.assertEqual(catalyst["subcategory"], "催化剂")
        self.assertEqual(catalyst["title"], "催化剂 · 发烟硫 · 1001")
        self.assertIn("简介: 旧版简介", catalyst["content"])
        self.assertIn("效果: 造成 {0} 点伤害", catalyst["content"])
        self.assertNotIn("H_Red", catalyst["content"])
        self.assertEqual(catalyst["meta"]["fields"]["简介"], "<H_Red_30_A>旧版简介</>")
        self.assertEqual(catalyst["meta"]["fields"]["卡片ID"], "1001")
        self.assertEqual(catalyst["meta"]["dataset"], "01_催化剂/01_全部催化剂_269条.csv")
        self.assertIsNotNone(ck.get_chunk(self.index, "hotel/catalyst/1002"))
        self.assertIsNotNone(ck.get_chunk(self.index, "hotel/event-option/2001"))

        step1 = ck.get_chunk(self.index, "hotel/level-step/10101-1")
        step2 = ck.get_chunk(self.index, "hotel/level-step/10101-2")
        self.assertIn("奖励: 金币", step1["content"])
        self.assertIn("奖励: 宝箱", step2["content"])
        self.assertIn("步数: 2", step2["content"])

        text = ck.get_chunk(self.index, "hotel/game-text/TIP_A")
        self.assertEqual(text["title"], "玩法文本 · TIP_A · 每日限定 特惠商品")
        self.assertIn("TransInfo: 每日限定 特惠商品", text["content"])
        self.assertNotIn("H_Yellow", text["content"])
        self.assertEqual(text["meta"]["decoded_fields"], {"TransInfo": True})
        self.assertEqual(
            text["meta"]["fields"]["TransInfo"],
            json.dumps("每日限定 <H_Yellow_30_A>特惠</>商品", ensure_ascii=False),
        )

        asset = ck.get_chunk(self.index, "hotel/asset/1")
        self.assertEqual(asset["title"], "素材索引 · 1 · png · 07_原始配置与素材/通用/Test__0.png")
        self.assertEqual(asset["meta"]["row"], 1)
        self.assertEqual(asset["meta"]["fields"]["类型"], "png")

        info = ck.get_chunk(self.index, "hotel/info/readme")
        self.assertEqual(info["subcategory"], "说明")
        self.assertEqual(info["content"], "旅馆资料说明\n原始素材仅供参考")
        self.assertEqual(info["source"], f"{self.root.name}/00_阅读我.txt")
        self.assertIsNotNone(ck.get_chunk(self.index, "hotel/info/catalyst-readme"))

    def test_hotel_search_docs_overview_and_manifest_note(self):
        hits = ck.search_knowledge(self.index, "发烟硫", category="hotel")
        self.assertIn("hotel/catalyst/1001", {item["id"] for item in hits})
        hits = ck.search_knowledge(self.index, "特惠", category="hotel", topic="玩法文本")
        self.assertTrue(hits)
        self.assertTrue(all(item["subcategory"] == "玩法文本" for item in hits))

        docs = self.out / "docs" / "hotel"
        index_md = (docs / "_index.md").read_text(encoding="utf-8")
        self.assertIn("# 希尔伯特旅馆补充资料文档索引", index_md)
        self.assertIn("| 催化剂 | 2 | [催化剂.md](催化剂.md) |", index_md)
        self.assertIn("原始字段值", index_md)
        catalyst_md = (docs / "催化剂.md").read_text(encoding="utf-8")
        self.assertTrue(catalyst_md.startswith("# 希尔伯特旅馆 · 催化剂\n"))
        self.assertIn("## 催化剂 · 发烟硫 · 1001", catalyst_md)
        self.assertIn("分块 `hotel/catalyst/1001`", catalyst_md)
        self.assertTrue((docs / "说明.md").is_file())

        readme = (self.out / "README.md").read_text(encoding="utf-8")
        self.assertIn("## 补充资料", readme)
        self.assertIn(f"| {self.root.name} | 24 | 22 | 2 | 希尔伯特旅馆_完整资料库_20261224.zip | 3 |", readme)
        self.assertIn("a" * 64, readme)
        self.assertIn("不随 ok-spa 仓库发布", readme)
        overview_doc = (self.out / "docs" / "00-概览.md").read_text(encoding="utf-8")
        self.assertIn("## 补充资料", overview_doc)
        overview = ck.get_chunk(self.index, "overview/pack")
        self.assertIn("hotel: 24", overview["content"])
        self.assertIn("补充资料库:", overview["content"])
        self.assertIn("hotel_chunks: 24", overview["content"])
        self.assertIn(self.root.name, overview["content"])

    def test_explicit_dir_missing_file_and_duplicate_key(self):
        self.assertEqual(ck.build_conversation_kb(
            self.db, self.tmp / "direct", supplements_dir=self.root
        )["stats"]["chunks"], 70)
        self.assertEqual(ck.build_conversation_kb(
            self.db, self.tmp / "parent", supplements_dir=self.root.parent
        )["stats"]["chunks"], 70)
        with self.assertRaisesRegex(FileNotFoundError, "未找到《希尔伯特旅馆》资料库"):
            ck.build_conversation_kb(
                self.db, self.tmp / "missing", supplements_dir=self.tmp / "no-such-dir"
            )
        self.assertFalse((self.tmp / "missing").exists())

        before = _sha256(self.index)
        (self.root / "05_旅馆层级房间路线" / "01_层级入口和难度.csv").unlink()
        with self.assertRaisesRegex(FileNotFoundError, "旅馆补充资料缺少数据文件"):
            ck.build_conversation_kb(self.db, self.out)
        self.assertEqual(_sha256(self.index), before)
        self.assertFalse((self.tmp / "knowledge.tmp").exists())

        self.root = _hotel_fixture(Path(tempfile.mkdtemp(dir=self.tmp)))
        pool = self.root / "01_催化剂" / "02_卡池直接引用_78条.csv"
        with pool.open("a", encoding="utf-8", newline="") as handle:
            csv.writer(handle).writerow(["1001", "重复主键", "卡池A"])
        with self.assertRaisesRegex(ValueError, "主键重复"):
            ck.build_conversation_kb(self.db, self.tmp / "bad", supplements_dir=self.root)
        self.assertFalse((self.tmp / "bad").exists())


class HotelSupplementCliTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.tmp = Path(cls._tmp.name)
        cls.db, cls.raw = _conversation_fixture(cls.tmp)
        cls.root = _hotel_fixture(cls.tmp)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_build_auto_discovers_hotel_and_cli_searches_it(self):
        out_dir = self.tmp / "auto-knowledge"
        code, out, err = _run_cli([
            "knowledge", "build", "--db", str(self.db), "--out", str(out_dir),
        ])
        self.assertEqual((code, err), (0, ""))
        result = json.loads(out)
        self.assertEqual(result["stats"]["chunks"], 70)
        self.assertEqual(result["coverage"]["hotel_csv_rows"], 22)
        index = out_dir / "index.sqlite"
        code, out, err = _run_cli([
            "knowledge", "search", "--index", str(index), "发烟硫",
            "--category", "hotel", "--json",
        ])
        self.assertEqual((code, err), (0, ""))
        self.assertIn("hotel/catalyst/1001", {item["id"] for item in json.loads(out)})
        code, out, err = _run_cli(["knowledge", "outline", "--index", str(index)])
        self.assertEqual((code, err), (0, ""))
        self.assertIn("对话知识库共 70 个分块", out)
        self.assertIn("[hotel] 24", out)

    def test_explicit_supplements_dir_and_missing_dir_error(self):
        out_dir = self.tmp / "explicit-knowledge"
        code, out, err = _run_cli([
            "knowledge", "build", "--db", str(self.db), "--out", str(out_dir),
            "--raw-dir", str(self.raw), "--supplements-dir", str(self.root),
        ])
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out)["stats"]["chunks"], 70)
        self.assertTrue((out_dir / "docs" / "hotel" / "_index.md").is_file())

        code, out, err = _run_cli([
            "knowledge", "build", "--db", str(self.db), "--out", str(self.tmp / "bad"),
            "--supplements-dir", str(self.tmp / "missing"),
        ])
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("未找到《希尔伯特旅馆》资料库", err)
        self.assertFalse((self.tmp / "bad").exists())


if __name__ == "__main__":
    unittest.main()
