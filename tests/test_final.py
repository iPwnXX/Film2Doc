"""最终稿和封存后的修订：用一份手写的小底稿，不碰素材。人物和情节都是编的。"""
import copy
import json
import tempfile
import unittest
from pathlib import Path

from tests import helpers
from core import common, final, final_check, lookup

A, B = "w0001-p1", "w0001-p2"
EV = dict(time_source="model", tol_ms=300)


def build(d: Path, sealed=True) -> Path:
    run = d / "01_底稿"
    names = {A: "戴草帽的船工", B: "Mara"}
    rows = [
        dict(id="w0001-sh-0001", win_id="w0001", track="shot", start_ms=0, end_ms=9000, observation="戴草帽的船工站在栈桥上，\n背后是灯塔。", on_screen=[A], scene="栈桥", shot_size="全景", anchor_ids=["c0001"], time_source="anchor", tol_ms=100, names={A: names[A]}),
        dict(id="w0002-sh-0001", win_id="w0002", track="shot", start_ms=9000, end_ms=20000, observation="Mara 收网。", on_screen=[B], names={B: "扎头巾的女人"}, names_now={B: "Mara"}, time_source="model", tol_ms=300),
        dict(id="w0001-sp-0001", win_id="w0001", track="speech", start_ms=1000, end_ms=3000, text="Mind the rope.", speaker_id=A, kind="dialogue", visibility="on", lips="moving", evidence=["heard", "seen"], names={A: names[A]}, **EV),
        dict(id="w0002-sp-0001", win_id="w0002", track="speech", start_ms=12000, end_ms=13000, text="Tide's turning.", speaker_id="unknown", candidates=[A, B], speaker_note="画外，两人都背着身", kind="dialogue", visibility="off", evidence=["heard"], names={A: names[A], B: "Mara"}, **EV),
        dict(id="w0002-sp-0002", win_id="w0002", track="speech", start_ms=14000, end_ms=15000, text="All boats return.", speaker_id="unknown", speaker_note="身份按内容判断：港口广播员", kind="dialogue", visibility="off", evidence=["heard"], ext=dict(role="港口广播员"), **EV),
        dict(id="w0001-so-0001", win_id="w0001", track="sound", start_ms=4000, end_ms=6000, observation="一声低沉的长响", kind="effect", loudness="clear", diegetic="unknown", evidence=["heard"], uncertain=True, uncertain_note="像雾号，也可能是船笛", **EV),
        dict(id="w0002-so-0001", win_id="w0002", track="sound", start_ms=5500, end_ms=6500, observation="又低又长的响声", kind="effect", loudness="weak", diegetic="unknown", evidence=["heard"], **EV),
    ]
    for t in ("shot", "speech", "visual", "sound"):
        common.atomic_write(run / "tracks" / f"{t}.jsonl", common.jsonl(e for e in rows if e["track"] == t))
    person = lambda i, **k: dict(id=i, type="person", names_heard=[], confidence="high", name=names[i], level="look", sure="high", ext=dict(members=[i, *(["w0002-p1"] if i == B else [])], linked_by=[], weak=[]), **k)
    common.dump_json(run / "cast.json", dict(people=[person(A, appearance="w0001：草帽，灰胡子\nw0002：换了雨衣", notes=[dict(text="怕打雷", about="trait", ms=2000, what="一响就缩肩", win_id="w0001", **{"from": "seen"})]),
                                                    person(B, former=["扎头巾的女人"], relations=[{"to": A, "is": "女儿", "ms": 12500, "from": "inferred", "what": "语气亲近"}])], labels=names, alias={A: A, B: B, "w0002-p1": B, "w0000-p1": A}, wrong={}, links=[], doubts=[], other_ages=[]))
    common.dump_json(run / "face_book.json", dict(people={}))
    ask = lambda i, **k: dict(id=i, win_id="w0001", kind="question", what="那声长响是什么", why="没拍到", who=[names[A]], **k)
    common.dump_json(run / "story.json", dict(so_far="船工在栈桥上等潮水。远处响了一声。Mara 收网。", keys=[dict(win_id="w0001", fact="船工在等人", ms=2000, what="一直看表", **{"from": "seen"})], open=[ask("t1")],
                                              closed=[ask("t2", closed=dict(win_id="w0002", result="likely", now="多半是退潮了", ms=12000, what="她说的那句", **{"from": "heard"}))], changed=[dict(win_id="w0002", was="天要亮了", now="是傍晚", ms=9500, what="灯塔刚亮", **{"from": "seen"})]))
    turn = dict(id=B, name="Mara", said="扎头巾的女人", before="扎头巾的女人", since=10000, level="name", sure="high", basis=[dict(ms=10000, what="有人喊她 Mara", **{"from": "heard"})])
    who = dict(w0001=[dict(id="p1", name=names[A]), dict(id="p2", name="扎头巾的女人")], w0002=[dict(turn, id="p1", same_as=B)])
    facts = [dict(fact="船工在等人", key=True, ms=2000, what="一直看表", **{"from": "seen"})]
    common.atomic_write(run / "understanding.jsonl", common.jsonl([dict(win_id="w0001", span_ms=[0, 9000], so_far="船工在栈桥上等潮水。天要亮了。", new=facts), dict(win_id="w0002", span_ms=[9000, 20000], so_far="船工在栈桥上等潮水。远处响了一声。Mara 收网。", no_change="只是收网",
                                                                            new=[dict(fact="灯塔亮了", key=False, ms=9500, what="灯塔刚亮", **{"from": "seen"})], people=[turn], moves=[dict(kind="renamed", id=B, **{"from": "扎头巾的女人", "to": "Mara"})])]))
    common.dump_json(run / "carry.json", dict(people=[dict(id="p1", name="戴草帽的船工", life=dict(text="从小在船上长大", ep="S01E01"))]))
    for w, a, b in (("w0001", 0, 10000), ("w0002", 8000, 20000)):
        common.dump_json(run / "receipts" / f"{w}.json", dict(win_id=w, status="done", origin_ms=a, local_dur_ms=b - a, fixes=[], people=who[w]))
    if sealed:
        common.atomic_write(d / "03_封存" / "校验清单.sha256", "".join(f"{common.file_sha(f)}  {f.relative_to(run)}\n" for f in sorted(run.rglob("*")) if f.is_file()))
    return run


def fix(i, before, after, **k):
    return {"target_id": i, "op": "edit", "before": before, "after": after, "from": "heard", "reason": "放慢重听"} | k


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = Path(t.name)
        self.run_ = build(self.d)

    def text(self):
        return Path(final.write(self.run_)["out"]).read_text(encoding="utf-8")

    def line(self, i):
        return next(x for x in self.text().split("\n") if x.startswith(f"- {i}｜"))

    def add(self, *rows):
        return final.revise(self.run_, list(rows), "核查的人")

    def refuse(self, word, *rows):
        with self.assertRaises(common.HarnessError) as e:
            self.add(*rows)
        self.assertIn(word, str(e.exception))
        self.assertFalse((self.d / final.LOG).exists())


class Text(Base):
    def test_header_reports_flags_without_counting_errors(self):
        f = final.Final(self.run_)
        f.rows["w0001-sp-0001"].update(uncertain=True, overlap_unconfirmed=True)
        f.rows["w0002-sp-0001"].update(uncertain=False, uncertain_note=None)
        header = final.markdown(f).split("## ")[0]
        self.assertIn("两段重叠处没对上的记录 1 条，标了拿不准的台词 1 条", header)

    def test_sound_source_does_not_imply_visibility(self):
        f = final.Final(self.run_)
        for code, meaning in (("diegetic", "片中人也能听到"), ("non_diegetic", "只有观众能听到")):
            row = dict(f.rows["w0001-so-0001"], diegetic=code, observation="一声长响，声源未入镜")
            self.assertIn("来源：" + meaning, f.line(row))

    def test_nothing_is_lost_and_the_sealed_draft_is_untouched(self):
        t = self.text()
        self.assertEqual(final_check.missing(self.run_, t), [])
        for x in ("栈桥上， / 背后是灯塔", "画面里的人：扎头巾的女人｜", "【后来揭晓：“扎头巾的女人”后来叫 Mara（0:00:10.000，w0002 起）】", "拿不准的说明：像雾号，也可能是船笛", "[港口广播员]：All boats return.", "说话人备注：画外，两人都背着身", "可能是：戴草帽的船工、Mara",
                  "0:00:04.000–0:00:06.000", "怕打雷", "w0002：换了雨衣", "对谁：戴草帽的船工｜是：女儿", "t1｜疑问｜没解开", "答案：多半是退潮了", "w0002#更正｜原来的说法：天要亮了", "w0001#事实1｜船工在等人", "没有登记，当作没核查过"):
            self.assertIn(x, t)
        self.assertNotIn("【改过", t.split("## 目录")[1])
        for x in (self.d / "03_封存/校验清单.sha256").read_text().splitlines():
            sha, name = x.split("  ")
            self.assertEqual(common.file_sha(self.run_ / name), sha)
        self.assertEqual([f.name for f in (self.d / final.OUT).iterdir()], [final.NAME])

    def test_index_points_at_the_right_lines(self):
        rows = self.text().split("\n")
        for x in rows:
            if x.startswith("- 第 "):
                n, w = int(x.split()[2]), x.split("｜")[1]
                self.assertTrue(rows[n - 1].startswith((f"## {w}｜", f"## {w}")), (n, w))
                self.assertTrue(rows[n + 1].startswith("- "), (n, w))

    def test_any_missing_piece_is_noticed(self):
        """正文里随便删掉一栏，核对都要查得出来。"""
        self.add(fix("w0001-so-0001", {"observation": "一声低沉的长响"}, {"observation": "一声雾号"}),
                 dict(target_id="w0002-so-0001", op="merge", into="w0001-so-0001", before={"observation": "又低又长的响声"}, reason="同一声", **{"from": "heard"}))  # 并进来的原条也写着依据、来源，不能拿它顶数
        t = self.text()
        rows, tried = t.split("\n"), 0
        self.assertEqual(final_check.missing(self.run_, t), [])
        for i, x in enumerate(rows):
            cells = x.split("｜")
            if i < next(n for n, y in enumerate(rows) if y.startswith("## w0001｜")) or not x.startswith("- "):
                continue
            for j in range(1, len(cells)):
                if cells[j] in ("总述", "声音和画面"):  # 行首已有编号，这一栏只是中文名
                    continue
                cut = "\n".join([*rows[:i], "｜".join(cells[:j] + cells[j + 1:]), *rows[i + 1:]])
                with self.subTest(x[:60], cell=cells[j]):
                    self.assertTrue(final_check.missing(self.run_, cut))
                tried += 1
        self.assertGreater(tried, 90)

    def test_incomplete_text_is_not_written(self):
        from unittest.mock import patch
        with patch.object(final, "markdown", return_value="# 空的\n"), self.assertRaises(common.HarnessError) as e:
            final.write(self.run_)
        self.assertEqual(e.exception.code, "FINAL_INCOMPLETE")
        self.assertFalse((self.d / final.OUT).exists())

    def test_how_far_it_was_checked(self):
        with self.assertRaises(common.HarnessError):
            final.set_checked(self.run_, "抽查过", "没有这份.md", "甲")
        (self.d / "核查报告.md").write_text("查了 20 条")  # 放在底稿旁边的，只写文件名
        final.set_checked(self.run_, "抽查过", "核查报告.md", "甲", "抽了 20 条", "2027-01-31")
        self.assertIn("核查程度：抽查过（2027-01-31，甲）。核查报告：核查报告.md。抽了 20 条", self.text())


class Revise(Base):
    def test_one_line_alias(self):
        key = "w0001-sp-0001"
        before = final.Final(self.run_).rows[key]
        self.add(fix(key, {"text": "Mind the rope."}, {"ext": {"speaker_as": "陌生人"}}))
        row = final.Final(self.run_).rows[key]
        for field in ("speaker_id", "lips", "visibility", "text", "names"):
            self.assertEqual(row[field], before[field])
        x = self.line(key)
        self.assertIn("｜陌生人：Mind the rope.", x)
        self.assertNotIn("戴草帽", x.partition("【")[0])
        self.assertIn("说话人原来写“戴草帽的船工”", x)
        self.assertIn("戴草帽的船工", self.line("w0001-sh-0001"))
        self.assertTrue(final_check.missing(self.run_, self.text().replace("陌生人：", "另一人：")))
        self.add({"op": "retract", "target_id": "x1", "reason": "撤回", "from": "seen"})
        self.assertIn("戴草帽的船工：Mind the rope.", self.line(key))


    def test_edit_shows_new_words_with_the_old_ones_beside(self):
        self.add(fix("w0001-so-0001", {"observation": "长响", "uncertain_note": "像雾号，也可能是船笛"}, {"observation": "雾号声", "uncertain": False, "uncertain_note": "和片头的雾号同一个音高"}, reason="和片头比过音高"))
        x = self.line("w0001-so-0001")
        self.assertIn("｜一声低沉的雾号声｜", x)
        self.assertIn("描述原来写“一声低沉的长响”", x)
        self.assertIn("理由：和片头比过音高。核查的人", x)
        self.assertNotIn("拿不准：是", x)

    def test_wrong_quote_wrong_id_or_no_reason_is_refused(self):
        good = fix("w0001-so-0001", {"observation": "一声低沉的长响"}, {"observation": "雾号"})
        self.refuse("对不上", good, fix("w0001-so-0001", {"observation": "一声尖响"}, {"observation": "雾号"}))
        self.refuse("原话没写", fix("w0001-so-0001", {}, {"observation": "雾号"}))
        self.refuse("没有编号是", fix("w0009-so-0001", {"observation": "x"}, {"observation": "雾号"}))
        self.refuse("reason", good | dict(reason=" "))
        self.refuse("from", good | {"from": "猜的"})
        self.refuse("原话对不上", fix("w0001-sp-0001", {"speaker_id": "Mara"}, {"speaker_id": "unknown", "speaker_note": "看不清"}))
        self.refuse("没有登记", fix("w0001-sp-0001", {"speaker_id": "戴草帽的船工"}, {"speaker_id": "老王"}))
        self.refuse("由程序写", fix("w0001-sp-0001", {}, {"win_id": "w0002"}))
        self.refuse("不能空着", dict(target_id=[], op="retract", before={}, reason="x", **{"from": "heard"}))
        self.refuse("超出全片", fix("w0002-sp-0002", {}, {"end_ms": "0:00:25.000"}))
        self.refuse("同一类", dict(target_id="w0002-so-0001", op="merge", into="w0001-sp-0001", before={"observation": "又低又长的响声"}, reason="同一声", **{"from": "heard"}))
        self.refuse("不早于", fix("w0001-sp-0001", {}, {"end_ms": "0:00:00.500"}))

    def test_a_guess_must_read_like_one(self):
        r = fix("w0001-so-0001", {"observation": "一声低沉的长响"}, {"observation": "雾号", "uncertain": False}, **{"from": ["heard", "inferred"]})
        self.refuse("凭推断", r)
        self.refuse("凭推断", r | dict(after={"observation": "可能是摄像机的响声"}))  # 不靠找字，带一个“像”字不算数
        self.refuse("凭推断", dict(target_id="w0001-sp-0001", op="swap", before="戴草帽的船工", after="Mara", reason="按内容猜的", **{"from": "inferred"}))
        self.add(r | dict(after={"observation": "雾号"}, uncertain=True))
        self.assertIn("拿不准：是", self.line("w0001-so-0001"))
        self.add(dict(target_id="w0001-sp-0001", op="swap", before="戴草帽的船工", after="Mara", reason="按内容猜的", uncertain=True, **{"from": "inferred"}))
        self.assertIn("没有定论", self.line("w0001-sp-0001"))

    def test_add_a_missed_line(self):
        new = dict(track="speech", start_ms="0:00:10.200", end_ms="0:00:11", text="Pull!", speaker_id="Mara", kind="对白", visibility="on", evidence=["听到"])
        self.refuse("speaker", dict(op="add", after={k: v for k, v in new.items() if k != "speaker_id"}, reason="漏记", **{"from": "听到"}))
        self.refuse("超出全片", dict(op="add", after=new | dict(start_ms=99000, end_ms=99500), reason="漏记", **{"from": "听到"}))
        got = self.add(dict(op="add", after=new, reason="漏记，重听补上", **{"from": "听到"}))
        self.assertEqual(got[0]["id"], "x1")
        x = self.line("w0002-sp-x1")
        self.assertIn("0:00:10.200–0:00:11.000｜台词 对白｜Mara：Pull!", x)
        self.assertIn("封存后补的 x1，看片时没有这一条", x)
        self.assertTrue(lookup.recall(self.run_, "Pull")["total"])

    def test_split_a_shot(self):
        self.add(dict(target_id="w0002-sh-0001", op="split", before={"observation": "Mara 收网。"}, at="0:00:15.000", shots=[dict(observation="Mara 收网。", on_screen=["Mara"]), dict(observation="网里只有一只靴子。")], reason="这里切了一刀", **{"from": "看到"}))
        self.assertIn("0:00:09.000–0:00:15.000", self.line("w0002-sh-0001"))
        self.assertIn("0:00:15.000–0:00:20.000｜镜头｜网里只有一只靴子。", self.line("w0002-sh-0001.2"))
        self.add(dict(target_id="w0002-sh-0001", op="split", before={"observation": "Mara 收网。"}, at="0:00:12.000", shots=[dict(observation="Mara 弯腰。"), dict(observation="她起身。")], reason="前半还有一刀", **{"from": "看到"}))
        self.assertIn("网里只有一只靴子。", self.line("w0002-sh-0001.2"))  # 再拆一次，不盖掉上次拆出来的
        self.assertIn("0:00:12.000–0:00:15.000｜镜头｜她起身。", self.line("w0002-sh-0001.3"))

    def test_people_summary_and_answers_can_be_changed(self):
        self.add(fix("so_far", {"so_far": "远处响了一声。"}, {"so_far": "远处响起雾号。"}),
                 fix("t1", {}, {"closed": dict(result="answered", now="是雾号")}),
                 fix(f"{A}#备注1", {"text": "怕打雷"}, {"text": "怕雾号"}),
                 dict(target_id=f"{A}#备注", op="add", after=dict(text="左手缺一指"), reason="近景看得清", **{"from": "seen"}),
                 dict(target_id=f"{B}#关系1", op="retract", before={"is": "女儿"}, reason="后来说是同事", **{"from": "heard"}),
                 fix(B, {"name": "Mara"}, {"name": "Mara Voss"}))
        t = self.text()
        self.assertIn("so_far｜总述｜船工在栈桥上等潮水。远处响起雾号。Mara 收网。", t)
        self.assertIn("原来写“远处响了一声。”，现在写“远处响起雾号。”", t)
        self.assertIn("t1｜疑问｜有答案｜那声长响是什么｜答案：是雾号", t)
        self.assertIn("怕雾号", self.line(f"{A}#备注1"))
        self.assertIn("左手缺一指", self.line(f"{A}#备注x4"))
        self.assertIn("已撤掉，不要当作片中内容", self.line(f"{B}#关系1"))
        self.assertIn("“扎头巾的女人”后来叫 Mara Voss", self.line("w0002-sh-0001"))
        self.assertIn("Mara 收网。", self.line("w0002-sh-0001"))  # 正文里的旧称呼不会自动替换
        who = lookup.who(self.run_, "Mara Voss")
        self.assertNotIn("relations", who)
        self.assertEqual([x["text"] for x in lookup.who(self.run_, A)["notes"]], ["怕雾号", "左手缺一指"])

    def test_one_mistake_in_many_places(self):
        """认错了人：先列出牵连的条目，再把确认过的编号写成一列一起换。"""
        ids = [x.split("｜")[0] for x in final.related(self.run_, "戴草帽的船工")]
        self.assertLessEqual({"w0001-sh-0001", "w0001-sp-0001", "w0002-sp-0001"}, set(ids))
        self.refuse("没有记", dict(target_id=["w0001-sh-0001", "w0001-so-0001"], op="swap", before="戴草帽的船工", after="Mara", reason="看错了", **{"from": "seen"}))
        got = self.add(dict(target_id=["w0001-sh-0001", "w0001-sp-0001"], op="swap", before="戴草帽的船工", after="Mara", reason="看错了", **{"from": "seen"}))
        self.assertEqual([r["target_id"] for r in got], ["w0001-sh-0001", "w0001-sp-0001"])
        self.assertIn("扎头巾的女人：Mind the rope.", self.line("w0001-sp-0001"))
        self.assertIn("说话人原来写“戴草帽的船工”", self.line("w0001-sp-0001"))
        self.assertNotIn("Mara", self.line("w0001-so-0001"))

    def test_merge_and_take_back(self):
        self.add(dict(target_id="w0002-so-0001", op="merge", into="w0001-so-0001", before={"observation": "又低又长的响声"}, after={"end_ms": 6500}, reason="同一声记了两条", **{"from": "heard"}))
        self.assertIn("并进来的原条 w0002-so-0001", self.line("w0001-so-0001"))
        self.assertNotIn("\n- w0002-so-0001｜", self.text())
        self.add(dict(target_id="x1", op="retract", reason="其实是两声"))
        self.assertIn("又低又长的响声", self.line("w0002-so-0001"))
        self.assertEqual(len((self.d / final.LOG).read_text().splitlines()), 2)  # 只增不改

    def test_retracted_record_is_marked_not_hidden(self):
        self.add(dict(target_id="w0001-so-0001", op="retract", before={"observation": "一声低沉的长响"}, reason="是机器杂音", **{"from": "heard"}))
        self.assertIn("已撤掉，不要当作片中内容", self.line("w0001-so-0001"))
        self.assertIn("已撤掉", str(lookup.recall(self.run_, "长响")["story"]))

    def test_closing_revisions_count_too(self):
        """收尾时写在 01_底稿 里的旧修订，没写原话也照样套，原话由程序补出来。"""
        d = self.d / "另一份"
        run = build(d, sealed=False)
        common.atomic_write(run / "revisions.jsonl", common.jsonl([dict(id="r1", target_id="w0001-so-0001", op="edit", after=dict(observation="雾号声"), reason="回听", at="2027-01-31T10:00:00+08:00"),
                                                                    dict(id="r2", target_id="w0001-sp-0001", op="edit", after=dict(text="Mind the robe."), reason="没采纳的", adopt=False)]))
        with self.assertRaises(common.HarnessError):
            final.revise(run, [fix("w0001-so-0001", {"observation": "雾号声"}, {"observation": "x"})], "甲")  # 没封存
        self.assertNotIn("checked", lookup.recall(run, "雾号声"))
        self.assertEqual(lookup.recall(run, "雾号声")["total"], 0)  # 还在看的片子，照旧只查当时写的
        helpers.seal(run)
        self.assertEqual(lookup.recall(run, "雾号声")["total"], 1)
        t = Path(final.write(run)["out"]).read_text(encoding="utf-8")
        self.assertIn("描述原来写“一声低沉的长响”", t)
        self.assertNotIn("robe", t)


class Later(Base):
    """只看到这一刻的观众还不知道的事，不写进正文。"""

    def later(self, **k):
        return dict(target_id="w0001-so-0001", op="later", before={"observation": "长响"}, known="0:00:15.000", now="是 Mara 吹的海螺", reason="15 秒拍到她放下海螺", **{"from": "seen"}) | k

    def test_the_words_stay_and_the_reveal_stands_beside(self):
        self.assertEqual(self.add(self.later())[0]["ext"]["known"], 15000)
        x = self.line("w0001-so-0001")
        self.assertNotIn("海螺", x.split("【")[0])
        self.assertIn("一声低沉的长响", x.split("【")[0])
        self.assertIn("【后来揭晓 x1，0:00:15.000（w0002）才知道：是 Mara 吹的海螺。", x)
        self.assertIn("w0002#揭晓 x1｜0:00:15.000｜是 Mara 吹的海螺｜说的是前面的 w0001-so-0001", self.text())
        self.assertIn("后来揭晓", str(lookup.recall(self.run_, "海螺")["rows"]))
        self.add(dict(target_id="x1", op="retract", reason="看错了"))
        self.assertNotIn("海螺", self.text().split("## 目录")[1])

    def test_a_guess_or_a_later_episode(self):
        self.refuse("凭推断", self.later(**{"from": "inferred"}))
        self.add(self.later(uncertain=True, **{"from": "inferred"}), self.later(target_id="w0001-sp-0001", before={"text": "Mind"}, known="S01E06 0:12:03", now="他是灯塔的主人"))
        self.assertIn("才知道（推断）", self.line("w0001-so-0001"))
        self.assertIn("S01E06 0:12:03.000才知道", self.line("w0001-sp-0001"))
        self.assertEqual(final_check.missing(self.run_, self.text()), [])

    def test_one_line_can_have_several_reveals(self):
        self.add(self.later(known="0:00:12.000", now="响声是从船上来的"), self.later(), self.later(known="0:00:19.000", now="海螺是船工送的"))
        x = self.line("w0001-so-0001")
        self.assertEqual(x.count("【后来揭晓"), 3)
        self.assertLess(x.index("船上来的"), x.index("船工送的"))
        self.assertEqual(final_check.missing(self.run_, self.text()), [])

    def test_a_change_made_while_watching_can_be_put_back(self):
        """看片途中、收尾时，把后来才知道的写进了前面的正文：退回当时的写法，另写后来揭晓。"""
        d = self.d / "另一份"
        run = build(d, sealed=False)
        r = common.load_json(run / "receipts/w0002.json")
        r["fixes"] = [dict(target_id="w0001-sp-0001", after=dict(speaker_id="p1"), was=dict(speaker_id=A), reason="后来看清戴草帽的是她扮的")]
        common.dump_json(run / "receipts/w0002.json", r)
        rows = [json.loads(x) for x in (run / "tracks/speech.jsonl").read_text(encoding="utf-8").splitlines()]
        rows[0] |= dict(speaker_id=B, names={B: "扎头巾的女人"}, names_now={B: "Mara"})
        common.atomic_write(run / "tracks/speech.jsonl", common.jsonl(rows))
        common.atomic_write(run / "revisions.jsonl", common.jsonl([dict(id="r1", target_id="w0001-so-0001", op="edit", after=dict(observation="Mara 吹海螺"), reason="15 秒看到海螺", at="2027-01-31T10:00:00+08:00")]))
        helpers.seal(run)
        put = dict(op="later", known="0:00:15.000", reason="15 秒才拍到", **{"from": "seen"})
        final.revise(run, [put | dict(target_id="w0002-改1", now="说话的是 Mara，戴着他的草帽"), put | dict(target_id="r1", now="是 Mara 吹的海螺")], "甲")
        t = Path(final.write(run)["out"]).read_text(encoding="utf-8").split("\n")
        a, b = (next(x for x in t if x.startswith(f"- {i}｜")) for i in ("w0001-sp-0001", "w0001-so-0001"))
        self.assertIn("｜戴草帽的船工：Mind the rope.", a.split("【")[0])
        self.assertIn("才知道：说话的是 Mara", a)
        self.assertIn("w0002-改1 提前写进了正文", a)
        self.assertIn("｜一声低沉的长响｜", b.split("【")[0])
        self.assertNotIn("Mara", a.split("【")[0] + b.split("【")[0])
        with self.assertRaises(common.HarnessError):  # 退过一次了
            final.revise(run, [put | dict(target_id="r1", now="是 Mara 吹的海螺")], "甲")

    def test_impossible_or_repeated_reveals_are_refused(self):
        self.refuse("known", self.later(known="0:00:99"))
        self.refuse("写过了", self.later(), self.later())
        self.add(self.later())
        with self.assertRaises(common.HarnessError):
            self.add(self.later())
        self.add(self.later(known="0:00:16.000"))  # 换一刻，是新的一次揭晓

    def test_the_episode_is_checked(self):
        run = build(self.d / "S01E02", sealed=True)
        go = lambda known: final.revise(run, [self.later(known=known)], "甲")
        build(self.d / "S01E03")
        for bad, why in (("S01E01 0:00:15", "前面"), ("S01E02 0:00:01", "不晚于"), ("S01E03 0:09:00", "超出"), ("V02 0:00:15", "写法不同")):
            with self.assertRaises(common.HarnessError) as e:
                go(bad)
            self.assertIn(why, str(e.exception))
        self.assertNotIn("ep", go("S01E02 0:00:15")[0]["ext"])
        self.assertEqual(go("S01E03 0:00:15")[0]["ext"]["ep"], "S01E03")

    def test_a_guessed_reveal_says_so_everywhere(self):
        self.add(self.later(uncertain=True, now="他是灯塔的主人", **{"from": "inferred"}))
        rows = [x for x in self.text().split("\n") if "他是灯塔的主人" in x]
        self.assertEqual(len(rows), 2)
        self.assertTrue(all("推断" in x for x in rows))
        self.assertIn("推断，没有定论｜他是灯塔的主人", str(lookup.recall(self.run_, "灯塔的主人")["story"]))
        self.assertTrue(final_check.missing(self.run_, self.text().replace("｜推断，没有定论", "")))

    def test_names_inside_a_joined_shot(self):
        """合并过的镜头里，各段原文带着自己的称呼对照，也不能提前印出后来的名字。"""
        run = build(self.d / "另一份", sealed=False)
        f = run / "tracks/shot.jsonl"
        rows = [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines()]
        rows[0]["ext"] = dict(parts=[dict(win_id="w0001", observation="远处有个女人。", on_screen=[B], names={B: "扎头巾的女人"}, names_now={B: "Mara"})])
        common.atomic_write(f, common.jsonl(rows))
        helpers.seal(run)
        r = final.write(run)
        x = next(x for x in Path(r["out"]).read_text(encoding="utf-8").split("\n") if x.startswith("- w0001-sh-0001｜"))
        self.assertNotIn("Mara", x.split("【")[0])
        self.assertIn("“扎头巾的女人”后来叫 Mara", x)
        self.assertEqual(r["early_names"], 1)  # 只剩描述里自己写的那一处

    def test_a_name_written_too_early_from_the_start(self):
        """第一遍就写早了，没有旧写法可退：先改成当时该有的叫法，再另写后来揭晓。原来写的名字留在改动说明里。"""
        i = "w0001-sp-0001"
        self.add(fix(i, {"speaker_id": "戴草帽的船工"}, {"speaker_id": "unknown", "visibility": "off", "speaker_note": "画外的男声", "ext": {"role": "画外男声"}}, reason="这时他还没露脸"),
                 self.later(target_id=i, before={"text": "Mind"}, known="0:00:09.000", now="说话的是戴草帽的船工"))
        x = self.line(i)
        self.assertIn("｜[画外男声]：Mind the rope.", x.split("【")[0])
        self.assertNotIn("船工", x.split("【")[0])
        self.assertIn("说话人原来写“戴草帽的船工”", x)
        self.assertIn("才知道：说话的是戴草帽的船工", x)
        self.assertEqual(final_check.missing(self.run_, self.text()), [])
        self.assertIn("Mind the rope", str(lookup.recall(self.run_, "戴草帽的船工")["rows"]))

    def test_the_record_of_the_cloud_setup_is_not_needed(self):
        """云端早期底稿多一份实际配置：只记用了什么模型和版本，不挡最终稿，也不写进去。"""
        common.dump_json(self.run_ / "actual-cloud.json", dict(vision="某模型", channel="某通道"))
        t = self.text()
        self.assertEqual(final_check.missing(self.run_, t), [])
        self.assertNotIn("某通道", t)

    def test_the_record_of_what_was_sent_is_not_needed(self):
        """直接收图收声的走法多一份送图记录：它是过程记录，不挡最终稿；真没见过的文件照样要说。"""
        run = build(self.d / "又一份", sealed=True)
        common.atomic_write(run / "received.jsonl", common.jsonl([dict(state="sent", n=1, win="w0001", sheets=[])]))
        self.assertEqual(final.write(run)["missing"], 0)
        common.atomic_write(run / "没见过.jsonl", "")
        with self.assertRaises(common.HarnessError):
            final.write(run)

    def after(self, people=None, recap=None):
        d = self.d / "02_观测"
        if people is not None:
            common.dump_json(d / "人物小传.json", dict(people=people, faces=[]))
        if recap is not None:
            common.atomic_write(d / "本集小结.md", recap)

    def test_what_was_written_after_the_whole_film(self):
        """看完整部才写的小传和小结存在底稿旁边，要带进来，放在会提前透露的那部分，能改、能搜，少一句都要报。"""
        self.after([dict(who="Mara", text="原来是灯塔的主人。\n一直瞒着船工。"), dict(who="戴草帽的船工", drop=True)], "潮水退了。她回了灯塔。\n")
        i = f"{B}#收尾小传"
        t = self.text()
        early, late = t.split(f"\n# {final.LATE}\n")
        self.assertNotIn("原来是灯塔的主人", early)
        self.assertIn(f"## {final.TAIL}\n", late)
        self.assertIn(f"- {i}｜Mara｜原来是灯塔的主人。 / 一直瞒着船工。", late)
        self.assertIn("- w0001-p1#收尾小传｜戴草帽的船工｜不用再带到下一部：是", late)
        self.assertIn("- w0001-p1#小传｜戴草帽的船工｜从小在船上长大", late)  # 前几部带来的照旧，两份不混
        self.assertIn("- recap｜看完整部后写的小结｜潮水退了。她回了灯塔。", late)
        for x in ("原来是灯塔的主人。", "她回了灯塔。", "｜不用再带到下一部：是"):
            self.assertTrue(final_check.missing(self.run_, t.replace(x, "")), x)
        self.assertTrue(final_check.missing(self.run_, early.replace("## w0001", "## w0001\n- " + i + "｜Mara｜原来是灯塔的主人。", 1) + f"\n# {final.LATE}\n" + late))
        for x in (f"- {i}｜Mara｜原来是灯塔的主人。 / 一直瞒着船工。", "- recap｜看完整部后写的小结｜潮水退了。她回了灯塔。"):  # 后面有，前面又多抄一份
            self.assertTrue(final_check.missing(self.run_, t.replace(f"\n# {final.LATE}\n", f"\n{x}\n\n# {final.LATE}\n")), x)
        self.refuse("本来就是看完才写的", self.later(target_id=i, before={"life": "灯塔"}))
        self.add(fix(i, {"life": "灯塔的主人"}, {"life": "灯塔看守"}), fix("recap", {"recap": "她回了灯塔。"}, {"recap": "她回了船上。"}))
        self.assertIn("｜原来是灯塔看守。 / 一直瞒着船工。｜【改过 x1", self.line(i))
        self.assertIn("现在写“她回了船上。”", self.text())
        self.assertIn(f"{final.TAIL}：{i}", str(lookup.recall(self.run_, "灯塔看守")["story"]))

    def test_says_so_when_the_afterword_is_out_of_reach(self):
        t = self.text()
        self.assertIn("看完整部后写的人物小传取不到：底稿旁边没有 02_观测", t)
        self.assertTrue(final_check.missing(self.run_, t.replace("看完整部后写的人物小传", "")))
        self.after(recap="潮水退了。")
        self.assertIn("人物小传没有：02_观测 里没有 人物小传.json", self.text())
        common.atomic_write(self.d / "02_观测" / "人物小传.json", "{")
        self.assertIn("人物小传读不出来", self.text())
        self.after([dict(who="没登记的人", text="守灯塔")])
        self.assertIn("- 人物册里没有的人｜没登记的人｜守灯塔", self.text())

    def test_what_earlier_episodes_brought_can_be_corrected(self):
        run = build(self.d / "带前情", sealed=False)
        s = common.load_json(run / "story.json")
        s["keys"] += [dict(win_id="w0000", fact="（S01E01）船工骗过 Mara", key=True), dict(win_id="w0000", fact="（S01E01）灯塔坏了", key=True)]
        common.dump_json(run / "story.json", s)
        helpers.seal(run)
        t = lambda: Path(final.write(run)["out"]).read_text(encoding="utf-8")
        self.assertIn("- w0000#要紧事2｜（S01E01）灯塔坏了", t())
        final.revise(run, [fix("w0000#要紧事1", {"fact": "骗过 Mara"}, {"fact": "没骗过 Mara"})], "甲")
        final.revise(run, [self.later(target_id="w0000#要紧事2", before={"fact": "灯塔坏了"}, now="是 Mara 弄坏的")], "甲")
        self.assertIn("- w0000#要紧事1｜（S01E01）船工没骗过 Mara｜要紧：是｜【改过 x1：事实原来写“（S01E01）船工骗过 Mara”", t())
        self.assertIn("才知道：是 Mara 弄坏的", t())
        self.assertTrue(final_check.missing(run, t().replace("- w0000#要紧事1｜", "- w0000#要紧事｜")))
        with self.assertRaises(common.HarnessError):
            final.revise(run, [fix("w0000#要紧事3", {"fact": "灯塔"}, {"fact": "船"})], "甲")

    def midway(self, name, known):
        """Mara 10 秒有了名字，20 秒又写成“穿雨衣的人”，30 秒换回来。known：20 秒那一段看片时就写明是同一个人；不然是当新人登记，30 秒那段才对上。"""
        run = build(self.d / name, sealed=False)
        rows = common.read_jsonl(run / "tracks/shot.jsonl")
        rows.append(dict(rows[1], id="w0003-sh-0001", win_id="w0003", start_ms=20000, end_ms=30000, observation="穿雨衣的人进屋。", names={B: "穿雨衣的人"}, names_now={B: "Mara"},
                         ext=dict(parts=[dict(id="w0003-sh-0002", observation="她关门。", on_screen=[B], names={B: "穿雨衣的人"}, names_now={B: "Mara"})])))
        common.atomic_write(run / "tracks/shot.jsonl", common.jsonl(rows))
        turn = lambda n, was, t, same=B: dict(id="p1", same_as=same, name=n, before=was, since=t)
        common.dump_json(run / "receipts/w0003.json", dict(win_id="w0003", status="done", origin_ms=20000, local_dur_ms=10000, fixes=[], people=[turn("穿雨衣的人", "Mara", 20000) if known else turn("穿雨衣的人", None, 20000, None)]))
        common.dump_json(run / "receipts/w0004.json", dict(win_id="w0004", status="done", origin_ms=30000, local_dur_ms=10000, fixes=[], people=[turn("Mara", "穿雨衣的人" if known else None, 30000)]))
        c = common.load_json(run / "cast.json")
        c["alias"] |= {"w0003-p1": B, "w0004-p1": B}
        c["people"][1]["former"].append("穿雨衣的人")
        c["people"][1]["ext"]["members"] += ["w0003-p1", "w0004-p1"]
        common.dump_json(run / "cast.json", c)
        helpers.seal(run)
        t = lambda: Path(final.write(run)["out"]).read_text(encoding="utf-8")
        return run, t, lambda i: next(x for x in t().split("\n") if x.startswith(f"- {i}｜"))

    def test_a_stranger_recognised_later_is_not_given_away(self):
        """当新人登记、后面才认出是前面那位的：揭晓时间写认出来的那一刻，不写更早有这个名字的那一刻；也不能随手把叫法改成名字。"""
        run, t, line = self.midway("后来才认出", False)
        self.assertIn("【后来揭晓：“穿雨衣的人”后来叫 Mara（0:00:30.000，w0004 起）】", line("w0003-sh-0001"))
        self.assertNotIn("同一个人", t().split("## ")[1])
        change = fix(B, {"called": "穿雨衣的人"}, {"called": "Mara"})
        for word, more in (("0:00:20.000 看片时还没认出来，要到 0:00:30.000 才认出他是 Mara.*later", {}), ("一起写", dict(known="0:00:12.000")), ("一起写", dict(by="人名条")), ("不早于", dict(known="0:00:20.000", by="人名条")), ("集号", dict(known="S01E02 0:00:12", by="人名条"))):
            with self.assertRaisesRegex(common.HarnessError, word):
                final.revise(run, [change | more], "甲")
        final.revise(run, [change | dict(known="0:00:12.000", by="人名条写着 MARA")], "甲")
        self.assertIn("画面里的人：Mara", line("w0003-sh-0001"))
        self.assertIn("中途的叫法原来写“穿雨衣的人”；那时已经认得出：0:00:12.000（w0002），人名条写着 MARA。", line(B))
        self.assertTrue(final_check.missing(run, t().replace("人名条写着 MARA", "")))
        with self.assertRaisesRegex(common.HarnessError, "known.*later 才写|才写"):
            final.revise(run, [fix("w0001-sp-0001", {"text": "rope"}, {"text": "ropes"}) | dict(by="人名条")], "甲")

    def test_a_wrong_name_used_midway_can_be_corrected(self):
        """名字早就有了，也认得出是谁，后面一段又写成别的叫法：只换那个叫法，更早的叫法和现在的称呼不动。"""
        run, t, line = self.midway("中途", True)
        self.assertIn("画面里的人：穿雨衣的人", line("w0003-sh-0001"))
        self.assertIn("【同一个人：“穿雨衣的人”就是 Mara，这个称呼从 0:00:10.000（w0002）起就有】", line("w0003-sh-0001"))  # 不写后来换回去的 30 秒
        for r in (fix("w0003-sh-0001", {"on_screen": ["穿雨衣的人"]}, {"on_screen": ["Mara"]}) | dict(before={"on_screen": [B]}), dict(fix("w0003-sh-0001", B, "Mara"), op="swap")):
            with self.assertRaisesRegex(common.HarnessError, "同一个.*只写 called"):  # 收下也不会变，不留空的“改过”
                final.revise(run, [r], "甲")
        with self.assertRaisesRegex(common.HarnessError, "扎头巾的女人、穿雨衣的人"):
            final.revise(run, [fix(B, {"called": "没这么叫过"}, {"called": "Mara"})], "甲")
        tips = []
        final.revise(run, [fix(B, {"called": "穿雨衣的人"}, {"called": "Mara"})], "甲", tips)
        self.assertIn("有 1 条，要另写 edit：w0003-sh-0001", tips[0])
        now = line("w0003-sh-0001")
        self.assertIn("画面里的人：Mara", now)
        self.assertNotIn("后来叫", now)
        self.assertEqual(now.count("穿雨衣的人"), 1)  # 只剩正文里那一处，等人改
        self.assertIn("画面里的人：扎头巾的女人", line("w0002-sh-0001"))
        self.assertIn("中途的叫法原来写“穿雨衣的人”", line(B))
        self.assertIn("旧称呼：扎头巾的女人｜", line(B))
        self.assertTrue(final_check.missing(run, t().replace("中途的叫法原来写“穿雨衣的人”", "")))
        with self.assertRaisesRegex(common.HarnessError, "要到 0:00:10.000 才认出"):  # 不能提前亮出名字
            final.revise(run, [fix(B, {"called": "扎头巾的女人"}, {"called": "Mara"})], "甲")
        final.revise(run, [dict(op="retract", target_id="x1", reason="试")], "甲")
        self.assertIn("画面里的人：穿雨衣的人", line("w0003-sh-0001"))

    def test_a_dropped_candidate_stays_in_the_note(self):
        """有意删掉的候选写在改动说明里，连同他后来叫什么，不算丢。"""
        run = build(self.d / "候选", sealed=False)
        rows = common.read_jsonl(run / "tracks/speech.jsonl")
        rows[1] |= dict(start_ms=9200, end_ms=9600, names={A: "戴草帽的船工", B: "扎头巾的女人"}, names_now={B: "Mara"})
        common.atomic_write(run / "tracks/speech.jsonl", common.jsonl(rows))
        helpers.seal(run)
        final.revise(run, [fix("w0002-sp-0001", {"candidates": ["戴草帽的船工", "Mara"]}, {"candidates": ["戴草帽的船工"]})], "甲")
        t = Path(final.write(run)["out"]).read_text(encoding="utf-8")
        line = next(x for x in t.split("\n") if x.startswith("- w0002-sp-0001｜"))
        self.assertIn("可能是：戴草帽的船工｜", line)
        self.assertIn("“扎头巾的女人”后来叫 Mara（0:00:10.000，w0002 起）", line.partition("【改过 x1")[2])
        self.assertTrue(final_check.missing(run, t.replace("“扎头巾的女人”后来叫 Mara", "")))

    def test_a_role_can_be_added_to_an_unknown_speaker(self):
        self.refuse("没有改动", fix("w0002-sp-0001", {"text": "Tide's turning."}, {"text": "Tide's turning."}))
        self.refuse("ext 的 role", fix("w0002-sp-0001", {"speaker_id": "unknown"}, {"speaker_id": "[港口管理员]", "candidates": []}))
        self.add(fix("w0002-sp-0001", {"speaker_id": "unknown"}, {"speaker_id": "unknown", "ext": {"role": "港口管理员"}}))
        self.assertIn("｜[港口管理员]：Tide's turning.｜", self.line("w0002-sp-0001"))
        self.assertIn("【改过 x1：说话人原来写“不知道”。", self.line("w0002-sp-0001"))

    def test_what_cannot_be_written_out_is_refused_at_once(self):
        """最终稿写不全的改法，写入时就拦下，不留到生成那一步才坏。"""
        real = final_check.missing
        self.addCleanup(setattr, final_check, "missing", real)
        final_check.missing = lambda run, text, rows=None: [*real(run, text, rows), *(["少了一栏"] if rows else [])]
        self.refuse("少了一栏", fix("w0002-sp-0001", {"text": "Tide's turning."}, {"text": "Tide's turned."}))

    def test_early_names_are_listed(self):
        got = final_check.early(self.run_, self.text())
        self.assertEqual([(x["name"], x["id"], x["within"]) for x in got], [("Mara", "w0002-sh-0001", True)])
        t = self.text().replace("｜船工在栈桥上等潮水。天要亮了。", "｜Mara 在栈桥上。")
        self.assertEqual(len(final_check.early(self.run_, t)), 1)  # 第一段看完是 10 秒，那时已经登记
        t = self.text().replace("｜一声低沉的长响", "｜Mara 吹海螺")
        self.assertIn("w0001-so-0001", [x["id"] for x in final_check.early(self.run_, t)])

    def test_what_was_thought_then_stays_as_written(self):
        """按句子是否相同去换会换错别的事，先不让改；全片的总述照常能改。"""
        for i in ("w0001#当时的理解", "w0001"):
            self.refuse("暂时不能改", fix(i, {"so_far": "船工在栈桥上等潮水。"}, {"so_far": "船工在栈桥上等船。"}))
            self.refuse("暂时不能改", self.later(target_id=i, before={"so_far": "天要亮了。"}))
        self.assertIn("暂时不能改，可能含后来已经查出的旧错", self.text())

    def test_revealed_at_the_very_start_of_a_later_episode(self):
        run = build(self.d / "S01E07", sealed=True)
        build(self.d / "S01E08")
        r = final.revise(run, [self.later(known="S1E8 0:00:00")], "甲")[0]
        self.assertEqual((r["ext"]["known"], r["ext"]["ep"]), (0, "S01E08"))
        t = Path(final.write(run)["out"]).read_text(encoding="utf-8")
        self.assertIn("S01E08 0:00:00.000才知道", t)
        self.assertIn("S01E08 0:00:00.000", str(lookup.recall(run, self.later()["now"])["rows"]))
        for bad, why in (("S01E08 0:00:00", "写过了"), ("S1E8 0:09:00", "超出"), ("S1E6 0:00:05", "前面")):
            with self.assertRaises(common.HarnessError) as e:
                final.revise(run, [self.later(known=bad)], "甲")
            self.assertIn(why, str(e.exception))

    def test_what_is_refused(self):
        self.refuse("known", self.later(known=None))
        self.refuse("不晚于", self.later(known="0:00:03.000"))
        self.refuse("超出全片", self.later(known="0:10:00.000"))
        self.refuse("now", self.later(now=""))
        self.refuse("before", self.later(before={}))
        self.refuse("不改正文", self.later(after={"observation": "海螺声"}))
        self.refuse("用 edit 改", self.later(target_id="so_far", before={"so_far": "远处响了一声。"}))
        self.refuse("只有 later", fix("w0001-so-0001", {"observation": "长响"}, {"observation": "雾号"}) | dict(known="0:00:15.000"))

    def test_an_edit_that_leans_on_later_evidence_is_asked_about(self):
        tips = []
        go = lambda why: final.revise(self.run_, [fix("w0001-sp-0001", {"text": "rope"}, {"text": "rope"}) | dict(after={"tone": why}, before={"tone": final.Final(self.run_).get("w0001-sp-0001").get("tone")}, reason=why)], "甲", tips)
        go("2 秒处重听")
        self.assertEqual(tips, [])
        go("和 12、15 秒她那两句比过")
        self.assertIn("later", tips[0])
        go("见 w0002")
        self.assertEqual(len(tips), 2)

    def test_a_new_speaker_is_written_as_known_then(self):
        self.add(dict(target_id="w0001-sp-0001", op="swap", before="戴草帽的船工", after="Mara", reason="看嘴形", **{"from": "seen"}))
        x = self.line("w0001-sp-0001")
        self.assertIn("｜扎头巾的女人：Mind the rope.", x)
        self.assertNotIn("Mara", x.split("｜【")[0])
        self.assertTrue("Mind the rope" in str(lookup.recall(self.run_, "Mara")["rows"]))

    def test_the_whole_story_comes_after_the_parts(self):
        t = self.text()
        parts, end = t.split("# " + final.LATE)
        self.assertNotIn("## 人物", parts)
        self.assertIn("w0002#称呼1｜扎头巾的女人 → Mara", parts)
        self.assertLess(parts.index("w0002-sp-0002"), parts.index("w0002#当时的理解"))
        for x in ("## 总述", "## 疑问", "## 人物"):
            self.assertIn(x, end)


class Check(Base):
    """核对自己另读底稿：写稿那边忘了读的，这里要抓得住。"""

    def test_lives_from_earlier_parts_and_marks_of_no(self):
        t = self.text()
        self.assertIn("前几部带来的，写到 S01E01", t)
        self.assertIn("w0002#没有新情况｜只是收网", t)
        self.assertIn("要紧：否", t)
        for x in ("从小在船上长大", "｜要紧：否", "- w0002#没有新情况｜只是收网"):
            self.assertTrue(final_check.missing(self.run_, t.replace(x, "")), x)

    def test_an_unknown_column_or_file_is_reported(self):
        t = self.text()
        story = common.load_json(self.run_ / "story.json")
        common.dump_json(self.run_ / "story.json", story | dict(mood="潮湿"))
        (self.run_ / "新文件.json").write_text("{}")
        got = "；".join(final_check.missing(self.run_, t))
        self.assertIn("mood", got)
        self.assertIn("新文件.json", got)

    def test_no_draft_is_an_error(self):
        with self.assertRaises(common.HarnessError):
            final.Final(self.d / "没有")


class Search(Base):
    def test_search_covers_notes_answers_and_old_words(self):
        for w in ("船笛", "退潮", "一直看表", "怕打雷", "两人都背着身"):
            r = lookup.recall(self.run_, w)
            self.assertTrue(r["total"] or r.get("story") or r["people"], w)
        self.assertEqual(lookup.recall(self.run_, "响度")["total"], 0)  # 栏目名不算内容
        self.add(fix("w0001-so-0001", {"observation": "一声低沉的长响"}, {"observation": "雾号声"}))
        for w in ("雾号声", "低沉的长响"):
            self.assertIn("描述原来写“一声低沉的长响”", str(lookup.recall(self.run_, w)["rows"]))
        self.assertIn("没有登记", lookup.recall(self.run_, "雾号声")["checked"])

    def test_old_words_bring_the_present_summary(self):
        self.add(fix("so_far", {"so_far": "远处响了一声。"}, {"so_far": "远处响起雾号。"}))
        r = lookup.recall(self.run_, "响了一声")
        self.assertIn("现在写“远处响起雾号。”，以现在的为准", str(r["story"]))
        self.assertIn("现在的总述里没有这句话", str(r["story"]))
        self.assertIn("远处响起雾号。", str(r["summary_now"]))
        self.assertNotIn("summary_now", lookup.recall(self.run_, "雾号，也可能"))

    def test_the_guide_example_really_works(self):
        """给别的 AI 看的那页里的例子，照抄就能收。"""
        page = next((x for p in Path(__file__).resolve().parents for x in (p / "docs" / "revisions.md", p / "rules" / "revisions.md") if x.exists()), None)
        if page is None:
            self.skipTest("这份仓库没带《怎么写修订》")
        page = page.read_text(encoding="utf-8")
        rows = json.loads(page.split("## 例子")[1].split("```json")[1].split("```")[0])
        self.assertGreater(len(self.add(*copy.deepcopy(rows))), 5)
        self.assertEqual(final_check.missing(self.run_, self.text()), [])


if __name__ == "__main__":
    unittest.main()
