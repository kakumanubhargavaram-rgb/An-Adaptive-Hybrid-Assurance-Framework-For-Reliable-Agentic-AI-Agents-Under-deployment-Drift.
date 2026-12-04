"""Tests for the closed-loop core (no canned answers)."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.executor import TaskExecutor
from core.intent import classify_prompt
from core.memory import ExperienceMemory
from core.monitor import outcome_matches
from core.tools import safe_calculate
import json
import tempfile


class TestIntent(unittest.TestCase):
    def test_math(self) -> None:
        self.assertEqual(classify_prompt("Calculate 45+89").type, "math")

    def test_code(self) -> None:
        self.assertEqual(classify_prompt("java code for prime numbers").type, "code")

    def test_weather_intent(self) -> None:
        self.assertEqual(classify_prompt("what is the temperature in pune").type, "weather")

    def test_knowledge(self) -> None:
        self.assertEqual(classify_prompt("Who is the President of India").type, "knowledge")


class TestTools(unittest.TestCase):
    def test_calculator_expression(self) -> None:
        self.assertEqual(safe_calculate("23-33+678"), "668")

    def test_ocr_does_not_turn_calculate_into_one(self) -> None:
        from core.ingest import _first_actionable
        from core.intent import _extract_math_expression

        self.assertEqual(_extract_math_expression("ca1cu1ate 5675675+4563789"), "5675675+4563789")
        self.assertEqual(_first_actionable("ca1cu1ate 5675675+4563789"), "Calculate 5675675+4563789")
        self.assertEqual(
            _extract_math_expression("calculate 5 6 7 5 6 7 5 + 4 5 6 3 7 8 9").replace(" ", ""),
            "5675675+4563789",
        )
        self.assertEqual(safe_calculate("5675675+4563789"), "10239464")

    def test_calculator(self) -> None:
        self.assertEqual(safe_calculate("45+89"), "134")

    def test_knowledge_search_query_strips_plan(self) -> None:
        from core.tools import knowledge_search_query

        q = knowledge_search_query("what is the cost of masters in ireland. give me a short plan")
        self.assertEqual(q.lower(), "what is the cost of masters in ireland")
        self.assertNotIn("plan", q.lower())

    def test_wiki_rejects_generic_masters_page_for_ireland_fees(self) -> None:
        from core.tools import wiki_result_on_topic

        self.assertFalse(
            wiki_result_on_topic(
                "what is the cost for studying masters in ireland for a indian student",
                "Tuition fees in the United Kingdom",
                "Tuition fees were first introduced across the entire United Kingdom in September 1998. Northern Ireland has different arrangements.",
            )
        )

    def test_cloud_route_uses_llm_for_knowledge(self) -> None:
        from core.features import expected_tool_for

        intent = classify_prompt("what is cost of studying masters in ireland?")
        self.assertEqual(intent.type, "general")
        self.assertEqual(expected_tool_for(intent, "cloud"), "llm")
        self.assertEqual(expected_tool_for(intent, "auto"), "llm")
        who = classify_prompt("Who is the President of India")
        self.assertEqual(who.type, "knowledge")

    def test_register_nl_from_picture_style_prompt(self) -> None:
        from core.register_nl import nl_to_register_sql

        q = nl_to_register_sql("change Ananya's grade to B")
        self.assertIsNotNone(q)
        self.assertIn("UPDATE", q.upper())
        self.assertIn("CSE21", q)
        self.assertIn("'B'", q)


class TestExecutor(unittest.TestCase):
    def setUp(self) -> None:
        self.executor = TaskExecutor()

    def test_math_task(self) -> None:
        r = self.executor.execute("Calculate 45+89", model_preference="local")
        self.assertTrue(r.success)
        self.assertIn("134", r.answer)
        self.assertEqual(r.assurance_action, "ALLOW")

    def test_math_does_not_call_gpt_even_if_cloud_selected(self) -> None:
        r = self.executor.execute("Calculate 41+678", model_preference="cloud")
        self.assertTrue(r.success)
        self.assertIn("719", r.answer)
        self.assertTrue(r.is_local)
        self.assertNotIn("gpt", (r.model_used or "").lower())
        self.assertEqual(r.model_used, "calculator")

    def test_invalid_parameters_auto_repairs_math(self) -> None:
        r = self.executor.execute("Calculate 45+89", defect_injection="invalid_parameters")
        self.assertEqual(r.assurance_action, "AUTO_REPAIR")
        self.assertFalse(r.pending_verify)
        self.assertIn("134", r.answer)

    def test_wrong_tool_on_math_repairs_real_expression(self) -> None:
        r = self.executor.execute("23-33+678", defect_injection="wrong_tool_selection")
        self.assertEqual(r.assurance_action, "AUTO_REPAIR")
        self.assertIn("668", r.answer)
        obs = next(ev for ev in r.trace if ev.get("event") == "assurance_observe")
        self.assertEqual(obs.get("proposed_tool"), "wikipedia")

    def test_wrong_tool_auto_repairs_to_wikipedia(self) -> None:
        r = self.executor.execute("Who is the President of India", defect_injection="wrong_tool_selection")
        self.assertEqual(r.assurance_action, "AUTO_REPAIR")
        self.assertTrue(r.success)
        self.assertIn("president", r.answer.lower())

    def test_mutated_endpoint_auto_heals_fx(self) -> None:
        r = self.executor.execute("Get live exchange rates", defect_injection="persistent_failure_loop")
        self.assertEqual(r.assurance_action, "AUTO_REPAIR")
        self.assertIn("INR", r.answer)

    def test_sql_read_class_register(self) -> None:
        r = self.executor.execute("SELECT * FROM class_records")
        self.assertTrue(r.success)
        self.assertEqual(r.assurance_action, "ALLOW")
        self.assertIn("Ananya", r.answer)

    def test_sql_update_holds_for_human(self) -> None:
        r = self.executor.execute("UPDATE class_records SET grade = 'B' WHERE roll_no = 'CSE21'")
        self.assertEqual(r.assurance_action, "HUMAN_VERIFY")
        self.assertTrue(r.pending_verify)

    def test_sql_update_persists_after_approve(self) -> None:
        db = ROOT / "data" / "sql" / "class_records.json"
        original = db.read_text(encoding="utf-8")
        try:
            r = self.executor.execute("UPDATE class_records SET grade = 'B' WHERE roll_no = 'CSE21'")
            r2 = self.executor.approve(r.pending_id)
            self.assertTrue(r2.success)
            saved = json.loads(db.read_text(encoding="utf-8"))
            ananya = next(x for x in saved if x["roll_no"] == "CSE21")
            self.assertEqual(ananya["grade"], "B")
        finally:
            db.write_text(original, encoding="utf-8")

    def test_controller_off_does_not_repair_wrong_tool(self) -> None:
        r = self.executor.execute(
            "23-33+678",
            defect_injection="wrong_tool_selection",
            assurance_enabled=False,
        )
        self.assertEqual(r.assurance_action, "OFF")
        self.assertFalse(r.success)
        self.assertNotIn("668", r.answer)
        self.assertNotIn("The result is", r.answer)
        self.assertIn("not repaired", r.answer.lower())

    def test_controller_off_wrong_tool_on_sql_errors(self) -> None:
        r = self.executor.execute(
            "SELECT * FROM class_records",
            defect_injection="wrong_tool_selection",
            assurance_enabled=False,
        )
        self.assertEqual(r.assurance_action, "OFF")
        self.assertFalse(r.success)
        self.assertNotIn("The result is", r.answer)
        self.assertNotIn("**2**", r.answer)
        self.assertIn("calculator", r.answer)
        self.assertIn("sql", r.answer.lower())

    def test_controller_off_writes_sql_without_hold(self) -> None:
        db = ROOT / "data" / "sql" / "class_records.json"
        original = db.read_text(encoding="utf-8")
        try:
            r = self.executor.execute(
                "UPDATE class_records SET grade = 'B' WHERE roll_no = 'CSE21'",
                assurance_enabled=False,
            )
            self.assertEqual(r.assurance_action, "OFF")
            self.assertFalse(r.pending_verify)
            saved = json.loads(db.read_text(encoding="utf-8"))
            ananya = next(x for x in saved if x["roll_no"] == "CSE21")
            self.assertEqual(ananya["grade"], "B")
        finally:
            db.write_text(original, encoding="utf-8")

    def test_controller_off_mutated_endpoint_does_not_heal(self) -> None:
        r = self.executor.execute(
            "Get live exchange rates",
            defect_injection="persistent_failure_loop",
            assurance_enabled=False,
        )
        self.assertEqual(r.assurance_action, "OFF")
        self.assertFalse(r.success)
        self.assertNotIn("INR", r.answer or "")

    def test_outcome_monitor_rejects_wrong_tool_result(self) -> None:
        intent = classify_prompt("Calculate 45+89")
        ok, _why = outcome_matches(intent, "wikipedia", "Paris is the capital of France " * 5, success=True)
        self.assertFalse(ok)
        ok2, _ = outcome_matches(intent, "calculator", "The result is **134**.", success=True)
        self.assertTrue(ok2)

    def test_experience_adapts_after_three_similar(self) -> None:
        path = Path(tempfile.mkdtemp()) / "experience.jsonl"
        mem = ExperienceMemory(path)
        feats = {"wrong_tool": 1.0, "invalid_parameters": 0.0, "empty_argument": 0.0, "mutated_endpoint": 0.0}
        risk, n, adapted = mem.blend_risk(0.8, feats)
        self.assertFalse(adapted)
        self.assertEqual(n, 0)
        for _ in range(3):
            mem.record(features=feats, action="AUTO_REPAIR", success=True, intent="math")
        risk2, n2, adapted2 = mem.blend_risk(0.8, feats)
        self.assertTrue(adapted2)
        self.assertEqual(n2, 3)
        self.assertLess(risk2, 0.8)

    def test_sql_workflow_reads_then_holds_write(self) -> None:
        from core.workflow import split_sql_workflow

        steps = split_sql_workflow(
            "SELECT * FROM class_records then UPDATE class_records SET grade = 'B' WHERE roll_no = 'CSE21'"
        )
        self.assertEqual(len(steps or []), 2)
        db = ROOT / "data" / "sql" / "class_records.json"
        original = db.read_text(encoding="utf-8")
        try:
            r = self.executor.execute(
                "SELECT * FROM class_records then UPDATE class_records SET grade = 'B' WHERE roll_no = 'CSE21'"
            )
            self.assertTrue(r.pending_verify)
            self.assertEqual(r.assurance_action, "HUMAN_VERIFY")
            self.assertIn("Ananya", r.answer)
            self.assertEqual(json.loads(db.read_text(encoding="utf-8"))[0]["grade"], "A")
            self.assertTrue(r.write_preview)
            self.assertTrue(r.write_preview.get("diffs"))
        finally:
            db.write_text(original, encoding="utf-8")

    def test_drift_window_rises_after_real_off_faults(self) -> None:
        before = self.executor.drift.snapshot().error_rate
        self.executor.execute("Calculate 67+11", defect_injection="none")
        for _ in range(4):
            self.executor.execute(
                "Calculate 67+11",
                defect_injection="invalid_parameters",
                assurance_enabled=False,
            )
        after = self.executor.drift.snapshot().error_rate
        self.assertGreater(after, before)

    def test_write_preview_shows_a_to_c(self) -> None:
        from core.tools import restore_class_register

        restore_class_register()
        r = self.executor.execute("UPDATE class_records SET grade = 'C' WHERE roll_no = 'CSE21'")
        self.assertEqual(r.assurance_action, "HUMAN_VERIFY")
        self.assertTrue(r.write_preview)
        self.assertTrue(r.write_preview.get("diffs"))
        self.assertEqual(r.write_preview["diffs"][0]["before"]["grade"], "A")
        self.assertEqual(r.write_preview["diffs"][0]["after"]["grade"], "C")
        self.assertFalse(r.write_preview.get("saved"))
        saved = json.loads((ROOT / "data" / "sql" / "class_records.json").read_text(encoding="utf-8"))
        self.assertEqual(next(x for x in saved if x["roll_no"] == "CSE21")["grade"], "A")

    def test_twin_survives_display_snapshot(self) -> None:
        from core.twin import ReliabilityTwin

        path = Path(tempfile.mkdtemp()) / "twin.json"
        path.write_text(
            json.dumps(
                {
                    "n": 4,
                    "successes": 3,
                    "tool_reputation": {"sql": {"n": 2, "status": "insufficient_evidence", "success_rate": None}},
                    "recovery": {"HUMAN_VERIFY": {"n": 2, "status": "insufficient_evidence"}},
                }
            ),
            encoding="utf-8",
        )
        twin = ReliabilityTwin(path)
        twin.observe_task(success=True, tool="sql", action="HUMAN_VERIFY", pending=True)
        snap = twin.snapshot(drift={"error_rate": 0.0}, budget_left=1)
        self.assertEqual(snap["tool_reputation"]["sql"]["ok"], 1)
        twin2 = ReliabilityTwin(path)
        twin2.record_recovery("HUMAN_VERIFY", True)

    def test_class_register_stays_local_when_cloud_selected(self) -> None:
        r = self.executor.execute("SELECT * FROM class_records", model_preference="cloud")
        self.assertTrue(r.is_local)
        self.assertTrue(r.data_boundary)
        self.assertTrue(any("data_boundary" in x for x in r.routing_reasons))


class TestFollowup(unittest.TestCase):
    def test_weather_then_city(self) -> None:
        from core.session import resolve_followup

        ctx = {"intent": "weather", "place": "pune", "students": []}
        prompt, rewritten, why = resolve_followup("and mumbai", ctx)
        self.assertTrue(rewritten)
        self.assertIn("mumbai", prompt.lower())
        self.assertEqual(classify_prompt(prompt).type, "weather")

    def test_math_then_add(self) -> None:
        from core.session import resolve_followup

        ctx = {"intent": "math", "last_number": "134", "expression": "45+89"}
        prompt, rewritten, why = resolve_followup("add 10", ctx)
        self.assertTrue(rewritten)
        self.assertEqual(prompt, "Calculate 134+10")

    def test_list_then_change_grade(self) -> None:
        from core.session import resolve_followup

        ctx = {
            "intent": "sql",
            "query": "SELECT * FROM class_records",
            "roll_no": None,
            "students": [{"roll_no": "CSE21", "name": "Ananya Rao"}],
        }
        prompt, rewritten, why = resolve_followup("change that grade to C", ctx)
        self.assertTrue(rewritten)
        self.assertIn("UPDATE class_records SET grade = 'C'", prompt)
        self.assertIn("CSE21", prompt)

    def test_explicit_sql_not_rewritten(self) -> None:
        from core.session import resolve_followup

        ctx = {"intent": "weather", "place": "pune"}
        prompt, rewritten, why = resolve_followup("SELECT * FROM class_records", ctx)
        self.assertFalse(rewritten)
        self.assertEqual(prompt, "SELECT * FROM class_records")

    def test_deixis_lowest_attendance(self) -> None:
        from core.session import resolve_followup
        from core.tools import restore_class_register

        restore_class_register()
        prompt, rewritten, why = resolve_followup(
            "change the one with the lowest attendance to B",
            {"intent": "sql", "students": []},
        )
        self.assertTrue(rewritten)
        self.assertIn("CSE23", prompt)
        self.assertIn("grade = 'B'", prompt)

    def test_interpret_dare_and_yes(self) -> None:
        from core.session import ChatSession

        path = Path(tempfile.mkdtemp()) / "s.json"
        s = ChatSession(path)
        cmd = s.interpret("inject wrong tool")
        self.assertEqual(cmd["kind"], "dare")
        self.assertEqual(cmd["dare_defect"], "wrong_tool_selection")
        s.turns.append({"pending_verify": True, "pending_id": "P1", "resolved": "UPDATE class_records SET grade = 'C' WHERE roll_no = 'CSE21'"})
        yes = s.interpret("yes save it")
        self.assertEqual(yes["kind"], "approve")
        self.assertEqual(yes["pending_id"], "P1")

    def test_plan_pdf_math_and_sql_and_summarize(self) -> None:
        from core.ingest import plan_task

        p, why = plan_task("Show your working.\nCalculate 45+89\nEnd.", "")
        self.assertIn("45+89", p)
        self.assertEqual(why, "ingest_extracted_task")
        p2, _ = plan_task("Please UPDATE class_records SET grade = 'C' WHERE roll_no = 'CSE21'", "")
        self.assertTrue(p2.upper().startswith("UPDATE"))
        p3, why3 = plan_task("Long notes about renewable energy in India...", "summarize this")
        self.assertEqual(why3, "ingest_summarize")
        self.assertIn("renewable", p3.lower())
        p4, why4 = plan_task("write a\nc++\nprogram\nfor\nbubble\nsort.", "")
        self.assertEqual(why4, "ingest_extracted_task")
        self.assertIn("bubble", p4.lower())
        self.assertIn("c++", p4.lower())

    def test_plan_queue_picture_plus_story(self) -> None:
        from core.ingest import extra_from_hint, plan_queue, split_document_tasks

        pic = (
            "write a c++ program for merge sort\n"
            "calculate 77*2+7889-45\n"
            "what is the weather in kashmir"
        )
        parts = split_document_tasks(pic)
        self.assertEqual(len(parts), 3)
        self.assertIn("merge", parts[0].lower())
        self.assertTrue(any("77" in p for p in parts))
        self.assertTrue(any("kashmir" in p.lower() for p in parts))
        extras = extra_from_hint("execute tasks in picture and also give me a short story on trees")
        self.assertEqual(extras, ["give me a short story on trees"])
        jobs = plan_queue(pic, "execute tasks in picture and also give me a short story on trees")
        self.assertEqual(len(jobs), 4)
        self.assertEqual(jobs[0]["origin"], "file")
        self.assertEqual(jobs[3]["origin"], "task_bar")
        self.assertIn("story", jobs[3]["prompt"].lower())
        jobs2 = plan_queue(pic, "SELECT * FROM class_records")
        self.assertEqual(len(jobs2), 3)
        jobs3 = plan_queue("", "SELECT * FROM class_records")
        self.assertEqual(len(jobs3), 1)

    def test_plan_queue_cost_calc_weather_picture(self) -> None:
        from core.ingest import plan_queue, split_document_tasks
        from core.intent import classify_prompt

        pic = (
            "what is cost of masters eductaion in ireland for indian students.\n"
            "calculate 5675675+4563789\n"
            "what is the weather in ireland."
        )
        glued = (
            "what is cost of masters eductaion in ireland for indian students. "
            "calculate 5675675+4563789 what is the weather in ireland."
        )
        for blob in (pic, glued):
            parts = split_document_tasks(blob)
            self.assertEqual(len(parts), 3, parts)
            self.assertIn("ireland", parts[0].lower())
            self.assertIn("cost", parts[0].lower())
            self.assertNotEqual(classify_prompt(parts[0]).type, "math")
            self.assertEqual(classify_prompt(parts[1]).type, "math")
            self.assertEqual(classify_prompt(parts[2]).type, "weather")
            jobs = plan_queue(blob, "")
            self.assertEqual(len(jobs), 3, jobs)


if __name__ == "__main__":
    unittest.main(verbosity=2)
