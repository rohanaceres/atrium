import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolation  # noqa: E402,F401  (must come first)
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "intake"))
import capture  # noqa: E402


def form(**kw):
    base = {"kind": "commitment", "title": "Review the API docs", "zone": "work", "day": "none",
            "month_day": 0, "month": 0, "time": "", "repeat": "none", "counterpart": ""}
    base.update(kw)
    return base


class ToArgs(unittest.TestCase):
    def test_plain(self):
        self.assertEqual(capture.to_args(form(), "Review the API docs"),
                         ["--title", "Review the API docs", "--zone", "work",
                          "--original", "Review the API docs"])

    def test_weekday_goes_to_the_command_as_a_word(self):
        args = capture.to_args(form(day="wednesday", time="18:00"), "x by Wednesday")
        self.assertEqual(args[-2:], ["--due", "quarta 18:00"])

    def test_her_words_overrule_the_models_day(self):
        self.assertEqual(capture.to_args(form(day="tomorrow", time="18:00"), "Enviar até terça")[-1],
                         "terca 18:00")
        self.assertEqual(capture.to_args(form(day="tomorrow", time="9:00"), "x for Monday's meeting")[-1],
                         "segunda 09:00")
        self.assertEqual(capture.to_args(form(day="tomorrow", time="09:00"), "x depois de amanhã")[-1],
                         "depois de amanha 09:00")
        self.assertEqual(capture.to_args(form(day="none"), "Dentista quinta-feira")[-1], "quinta 18:00")

    def test_a_day_she_did_not_write_is_dropped(self):
        self.assertNotIn("--due", capture.to_args(form(day="today", time="09:00"), "Trocar filtro"))

    def test_two_days_or_a_clock_offset_are_declined(self):
        for day, text in (("date", "x"), ("month_day", "terça dia 5"),
                          ("today", "call back in 14 minutes"), ("today", "ligar daqui a 2 horas")):
            with self.assertRaises(capture.Unfit):
                capture.to_args(form(day=day, time="09:00", month_day=5), text)
        with self.assertRaises(capture.Unfit):
            capture.to_args(form(day="none"), "segunda ou terça")

    def test_missing_time_gets_default(self):
        self.assertEqual(capture.to_args(form(day="tomorrow", time="soon"), "x amanhã")[-1], "amanha 18:00")

    def test_numbered_day_is_the_next_one_with_offset(self):
        due = capture.to_args(form(day="month_day", month_day=10, time="09:00"), "pagar dia 10")[-1]
        self.assertRegex(due, r"^\d{4}-\d\d-10T09:00:00[+-]\d\d:\d\d$")
        self.assertGreater(due[:10], __import__("datetime").date.today().isoformat())
        due = capture.to_args(form(day="month_day", month_day=5, month=12, time="18:00"), "até 5 de dezembro")[-1]
        self.assertRegex(due, r"^\d{4}-12-05T18:00:00")
        with self.assertRaises(capture.Unfit):
            capture.to_args(form(day="month_day", month_day=31, month=2, time="18:00"), "31 de fevereiro")
        with self.assertRaises(capture.Unfit):
            capture.to_args(form(day="month_day", month_day=10, time="18:00"), "no number here")

    def test_month_end(self):
        due = capture.to_args(form(day="month_end", time="18:00"), "até o fim do mês")[-1]
        self.assertRegex(due, r"^\d{4}-\d\d-(28|29|30|31)T18:00:00")

    def test_repeat(self):
        with self.assertRaises(capture.Unfit):
            capture.to_args(form(repeat="weekly"), "x")
        self.assertEqual(capture.to_args(form(repeat="daily", time="08:00"), "todo dia às 8h")[-4:],
                         ["--due", "hoje 08:00", "--repeat", "daily"])
        args = capture.to_args(form(day="friday", time="18:00", repeat="weekly"), "toda sexta")
        self.assertEqual(args[-4:], ["--due", "sexta 18:00", "--repeat", "weekly"])

    def test_counterpart_must_appear_in_the_message(self):
        self.assertIn("Rafael", capture.to_args(form(counterpart="Rafael"), "Follow up with Rafael"))
        self.assertNotIn("--counterpart", capture.to_args(form(counterpart="Rafael"), "Follow up"))

    def test_zones_of_the_key(self):
        self.assertEqual(capture.schema_for(["work"])["properties"]["zone"]["enum"], ["work"])
        self.assertEqual(capture.schema_for(None), capture.SCHEMA)
        self.assertIn("work", capture.to_args(form(), "x", ["work"]))
        with self.assertRaises(capture.Unfit):
            capture.to_args(form(zone="personal"), "x", ["work", "career"])

    def test_declines(self):
        for bad in (form(kind="other"), form(title=""), form(zone="home"), form(day="someday"),
                    form(repeat="yearly"), "text", None):
            with self.assertRaises(capture.Unfit):
                capture.to_args(bad, "x")


if __name__ == "__main__":
    unittest.main()
