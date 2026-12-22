import unittest
from pathlib import Path
import tempfile
from types import SimpleNamespace as Obj
from cogs.tournaments import tournament_flow as flow, tournament_winner as winner


class WinnerTests(unittest.TestCase):
    def test_explicit_result(self):
        self.assertEqual(winner.strict_result("Moonlight Wolves vs Destiny\nDestiny won the game by 1 wicket","Moonlight Wolves","Destiny"),
                         ("Destiny","Moonlight Wolves","won by 1 wicket"))
        self.assertEqual(winner.strict_result("Destiny vs Moonlight Wolves\nMoonlight Wolves won the match by 32 runs","Moonlight Wolves","Destiny"),
                         ("Moonlight Wolves","Destiny","won by 32 runs"))

    def test_ambiguous_or_invalid_ocr(self):
        for text in ["Moonlight Wolves won by 5 runs","Moonlight Wolves vs Destny Moonlight Wolves won by 5 runs",
                     "Moonlight Wolves vs Destiny Match tied", "Moonlight Wolves vs Destiny Destiny won by 0 runs",
                     "Moonlight Wolves vs Destiny Moonlight Wolves won by 5 runs Destiny won by 3 wickets"]:
            with self.subTest(text=text):
                self.assertIsNone(winner.strict_result(text,"Moonlight Wolves","Destiny"))
        self.assertIsNone(winner.strict_result("Moonlight Wolves won by 5 runs","Moonlight Wolves","Wolves"))

    def test_unique_match(self):
        s={}
        f={"a":"Destiny","b":"Moonlight Wolves"}
        text="Destiny vs Moonlight Wolves Destiny won by 5 runs"
        self.assertEqual(winner.identify_scorecard(text,[(s,f)])[2],"Destiny")
        self.assertIsNone(winner.identify_scorecard(text,[(s,f),(s,dict(f))]))

    def test_trusted_images_only(self):
        attachment=Obj(filename="result.png",content_type="image/png",url="https://cdn.discordapp.com/attachments/55/77/result.png?ex=1")
        message=Obj(guild=Obj(id=1),author=Obj(id=winner.TRUSTED_AUTHOR,bot=True),webhook_id=None,
                    content="Result Scorecard",attachments=[attachment],embeds=[])
        self.assertEqual(winner.direct_scorecard_images(message)[0][2],"/attachments/55/77/result.png")
        message.author=Obj(id=123,bot=True)
        self.assertEqual(winner.direct_scorecard_images(message),[])
        message.author=Obj(id=winner.TRUSTED_AUTHOR,bot=True)
        message.content="Other image"
        self.assertEqual(winner.direct_scorecard_images(message),[])
        message.content="Result Scorecard"
        attachment.url="https://example.com/attachments/55/77/result.png"
        self.assertEqual(winner.direct_scorecard_images(message),[])
        message.webhook_id=42
        self.assertEqual(winner.direct_scorecard_images(message),[])

    def test_scorecard_reservation_and_mode(self):
        with tempfile.TemporaryDirectory() as d:
            store=flow.FlowStore(Path(d)/"db")
            self.assertIsNone(store.enqueue(1,1,"winner_scan","123",{}))
            store.set_mode(1,"winner","approval")
            scan=store.enqueue(1,1,"winner_scan","123",{})
            proposal=store.enqueue(1,1,"winner","f:123",{})
            self.assertEqual(store.claim(1,1)["id"],scan)
            self.assertIsNone(store.claim(1,1))
            self.assertTrue(store.reserve_scorecard(1,1,"f",123,"hash"))
            self.assertTrue(store.reserve_scorecard(1,1,"f",123,"hash"))
            self.assertFalse(store.reserve_scorecard(1,2,"f",124,"hash"))
            self.assertFalse(store.reserve_scorecard(2,1,"f",123,"hash"))
            self.assertTrue(store.scorecard_reserved(1,1,"f",123,"hash"))
            self.assertTrue(store.decide(1,1,proposal,True))
            job=store.claim(1,1)
            self.assertIn('"approved":1',job["payload"])
            store.set_mode(1,"winner","stopped")
            self.assertIsNone(store.enqueue(1,1,"winner","other",{}))
