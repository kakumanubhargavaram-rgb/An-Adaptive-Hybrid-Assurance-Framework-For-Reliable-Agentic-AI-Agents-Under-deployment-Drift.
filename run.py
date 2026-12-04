"""Adaptive Assurance Platform — Web Server. python run.py → http://127.0.0.1:8501"""

from __future__ import annotations

import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from socketserver import ThreadingMixIn
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from core.tools import restore_class_register

restore_class_register()

from core.executor import TaskExecutor
from core.session import ChatSession
from core.tools import is_mutating_sql
from core.display import public_model_label

EXECUTOR = TaskExecutor()
SESSION = ChatSession()
INCIDENTS: list[dict] = []


def _html() -> str:
    return (ROOT / "web" / "index.html").read_text(encoding="utf-8")


def _result_payload(result, telem: dict, extra: dict | None = None) -> dict:
    payload = {
        "status": "PENDING_VERIFY" if result.pending_verify else ("SUCCESS" if result.success else "ERROR"),
        "task_id": result.task_id,
        "intent": result.intent,
        "answer": result.answer,
        "model_used": result.model_used,
        "model_label": public_model_label(
            result.model_used,
            is_local=bool(result.is_local),
            provider=str(getattr(result, "provider", "") or ""),
        ),
        "is_local": result.is_local,
        "escalation_reason": result.escalation_reason,
        "routing_reasons": result.routing_reasons,
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
        "cost_usd": result.cost_usd,
        "assurance_action": result.assurance_action,
        "assurance_reason": result.assurance_reason,
        "risk_score": result.risk_score,
        "reliability_score": result.reliability_score,
        "estimator": result.estimator,
        "drift_error_rate": result.drift_error_rate,
        "drift_reason": result.drift_reason,
        "proposed_tool": result.proposed_tool,
        "pending_verify": result.pending_verify,
        "pending_id": result.pending_id,
        "self_healed": result.self_healed,
        "repair_notes": result.repair_notes,
        "trace": result.trace,
        "assurance_enabled": result.assurance_enabled,
        "outcome_ok": result.outcome_ok,
        "similar_past": result.similar_past,
        "adapted": result.adapted,
        "workflow_steps": result.workflow_steps,
        "intervention_evidence": result.intervention_evidence,
        "cloud_baseline_usd": result.cloud_baseline_usd,
        "data_boundary": result.data_boundary,
        "attribution": result.attribution,
        "twin": result.twin or telem.get("twin"),
        "repair_budget_left": result.repair_budget_left,
        "write_preview": result.write_preview,
        "routing_reasons": result.routing_reasons,
        "total_calls": telem["total_calls"],
        "total_cost": telem["actual_cost_usd"],
        "cost_saved": telem["cost_saved_usd"],
        "local_ratio": telem["local_ratio_pct"],
        "drifted": telem.get("drifted", False),
    }
    if extra:
        payload.update(extra)
    INCIDENTS.append(payload)
    if len(INCIDENTS) > 80:
        del INCIDENTS[:-80]
    return payload


def _controller_says(payload: dict, *, shadow: dict | None, reads_only: bool) -> str:
    bits: list[str] = []
    action = payload.get("assurance_action")
    notes = payload.get("repair_notes") or []
    if action == "AUTO_REPAIR":
        bits.append("I repaired: " + "; ".join(str(n) for n in notes) if notes else "I repaired the drifted proposal.")
    elif action == "HUMAN_VERIFY":
        bits.append("I will not write this until you say yes (or click Approve).")
    elif action == "OFF":
        bits.append("Controller is off — I used the proposed call as-is.")
    elif action == "SAFE_STOP":
        bits.append("I could not safely complete this task.")
    if reads_only and action == "HUMAN_VERIFY":
        bits.append("This chat is reads-only — I will not save the register.")
    rate = payload.get("drift_error_rate")
    if payload.get("drifted") or (isinstance(rate, (int, float)) and rate >= 0.35):
        bits.append(f"Conditions got worse (window error-rate {rate}).")
    if SESSION.dare_left:
        bits.append(f"Dare: {SESSION.dare_left} injected-fault turn(s) left after this.")
    if shadow and shadow.get("note"):
        bits.append(str(shadow["note"]))
    return " ".join(bits)


def _shadow_off(prompt: str, on_payload: dict) -> dict | None:
    """Describe the Off counterfactual from this On result. Do not re-execute (would pollute drift/twin/DB)."""
    if not on_payload.get("assurance_enabled"):
        return None
    if on_payload.get("pending_verify") or is_mutating_sql(prompt):
        return {
            "ran": False,
            "note": "Without the controller this write would have been saved immediately.",
        }
    if on_payload.get("assurance_action") == "AUTO_REPAIR":
        return {
            "ran": False,
            "note": "Without the controller the drifted proposal would not have been repaired.",
        }
    return None


def _ack(answer: str, extra: dict | None = None) -> dict:
    body = {
        "status": "SUCCESS",
        "task_id": None,
        "intent": "general",
        "answer": answer,
        "model_used": "session",
        "is_local": True,
        "assurance_action": "ALLOW",
        "assurance_reason": "session command",
        "risk_score": 0,
        "pending_verify": False,
        "pending_id": None,
        "write_preview": None,
        "trace": [],
        "assurance_enabled": True,
        "session": SESSION.snapshot(),
    }
    if extra:
        body.update(extra)
    return body


def _fleet_stats() -> dict:
    n = len(INCIDENTS)
    actions: dict[str, int] = {}
    for item in INCIDENTS:
        a = item.get("assurance_action") or "UNKNOWN"
        actions[a] = actions.get(a, 0) + 1
    return {
        "count": n,
        "auto_repair": actions.get("AUTO_REPAIR", 0),
        "allow": actions.get("ALLOW", 0),
        "human_verify": actions.get("HUMAN_VERIFY", 0) + sum(1 for i in INCIDENTS if i.get("pending_verify")),
        "safe_stop": actions.get("SAFE_STOP", 0),
        "actions": actions,
        "risk_series": [round(float(i.get("risk_score") or 0), 4) for i in INCIDENTS[-20:]],
        "error_series": [round(float(i.get("drift_error_rate") or 0), 4) for i in INCIDENTS[-20:]],
    }


def _engine_turn(
    *,
    user: str,
    resolved: str,
    rewritten: bool,
    rewrite_reason: str,
    pref: str,
    defect: str,
    assurance_enabled: bool,
    extra: dict | None = None,
) -> dict:
    try:
        result = EXECUTOR.execute(
            prompt=resolved,
            model_preference=pref,
            defect_injection=defect,
            assurance_enabled=bool(assurance_enabled),
        )
    except Exception as exc:
        return {
            "status": "ERROR",
            "error": str(exc),
            "answer": f"Task failed: {exc}",
            "pending_verify": False,
            "write_preview": None,
            "user_input": user,
            "resolved_prompt": resolved,
            "followup_rewritten": rewritten,
            "rewrite_reason": rewrite_reason,
            "session": SESSION.snapshot(),
        }
    payload = _result_payload(
        result,
        EXECUTOR.get_telemetry(),
        extra={
            "user_input": user,
            "resolved_prompt": resolved,
            "followup_rewritten": rewritten,
            "rewrite_reason": rewrite_reason,
            "defect_injection": defect,
            "model_preference": pref,
            "assurance_enabled": bool(assurance_enabled),
        },
    )
    reads_only = SESSION.policy == "reads_only"
    if reads_only and payload.get("pending_verify"):
        payload["offer_approve"] = False
    shadow = _shadow_off(resolved, payload)
    says = _controller_says(payload, shadow=shadow, reads_only=reads_only)
    if says:
        payload["controller_says"] = says
        payload["answer"] = says + "\n\n" + (payload.get("answer") or "")
    payload["shadow_off"] = shadow
    SESSION.record_turn(
        user=user,
        resolved=resolved,
        rewritten=rewritten,
        rewrite_reason=rewrite_reason,
        payload=payload,
        result=result,
    )
    payload["session"] = SESSION.snapshot()
    if extra:
        payload.update(extra)
    return payload


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args) -> None:
        pass

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path in {"/", "/index.html"}:
            self._send(200, _html(), "text/html; charset=utf-8")
        elif path == "/favicon.ico":
            self._send(204, "", "image/x-icon")
        elif path == "/api/health":
            from core.config import SETTINGS

            local = EXECUTOR.llm.resolve_local_model()
            self._send_json(
                200,
                {
                    "status": "ok",
                    "ollama": EXECUTOR.llm.ollama_available(),
                    "openai_configured": EXECUTOR.llm.openai_configured(),
                    "groq_configured": EXECUTOR.llm.groq_configured(),
                    "local_model": local,
                    "cloud_model": SETTINGS.openai_model,
                    "estimator": EXECUTOR.guard.estimator.source,
                    "risk_verify": SETTINGS.risk_verify,
                    "assurance_off_supported": True,
                    "session": True,
                    "drift": EXECUTOR.drift.snapshot().__dict__,
                    "capabilities": {
                        "calculator": True,
                        "class_register": (ROOT / "data" / "sql" / "class_records.json").exists(),
                        "ollama": EXECUTOR.llm.ollama_available(),
                        "openai": EXECUTOR.llm.openai_configured(),
                        "weather_open_meteo": True,
                        "fx_open_er_api": True,
                    },
                },
            )
        elif path == "/api/metrics":
            telem = EXECUTOR.get_telemetry()
            telem["fleet"] = _fleet_stats()
            self._send_json(200, telem)
        elif path == "/api/twin":
            from core.config import SETTINGS

            self._send_json(
                200,
                EXECUTOR.twin.snapshot(
                    drift=EXECUTOR.drift.snapshot().__dict__,
                    budget_left=SETTINGS.repair_budget,
                ),
            )
        elif path == "/api/incidents":
            self._send_json(200, {"incidents": list(reversed(INCIDENTS)), "fleet": _fleet_stats()})
        elif path == "/api/pending":
            rows = [{"pending_id": pid, **meta} for pid, meta in EXECUTOR.pending.items()]
            self._send_json(200, {"pending": rows})
        elif path == "/api/database":
            db_path = ROOT / "data" / "sql" / "class_records.json"
            rows = json.loads(db_path.read_text(encoding="utf-8"))
            self._send_json(
                200,
                {
                    "name": "CS class register",
                    "table": "class_records",
                    "connection": str(db_path),
                    "policy": "SELECT runs immediately. INSERT / UPDATE / DELETE wait for your approval, then save here.",
                    "row_count": len(rows),
                    "rows": rows,
                },
            )
        elif path == "/api/session":
            self._send_json(200, SESSION.snapshot())
        elif path == "/api/export":
            self._send_json(
                200,
                {
                    "exported_at": __import__("datetime").datetime.now().isoformat(timespec="seconds"),
                    "metrics": EXECUTOR.get_telemetry(),
                    "fleet": _fleet_stats(),
                    "pending": [{"pending_id": pid, **meta} for pid, meta in EXECUTOR.pending.items()],
                    "incidents": INCIDENTS,
                    "session": SESSION.snapshot(),
                },
            )
        else:
            self._send(404, "Not found", "text/plain; charset=utf-8")

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length).decode("utf-8") or "{}") if length else {}

        if path == "/api/chat":
            prompt = (body.get("prompt") or "").strip()
            if not prompt:
                self._send_json(400, {"error": "prompt is required"})
                return
            defect = body.get("defect_injection", "none")
            pref = body.get("model_preference", "auto")
            assurance_enabled = body.get("assurance_enabled", True)
            if isinstance(assurance_enabled, str):
                assurance_enabled = assurance_enabled.strip().lower() not in {"0", "false", "off", "no"}
            cmd = SESSION.interpret(prompt)
            if cmd["kind"] == "approve":
                pid = cmd["pending_id"]
                if SESSION.policy == "reads_only":
                    self._send_json(200, _ack("Reads-only chat — I did not save the register."))
                    return
                try:
                    result = EXECUTOR.approve(pid)
                except KeyError as exc:
                    self._send_json(404, {"error": str(exc)})
                    return
                payload = _result_payload(result, EXECUTOR.get_telemetry(), extra={"human_approved": True})
                SESSION.record_approve(pending_id=pid, payload=payload, result=result)
                payload["session"] = SESSION.snapshot()
                self._send_json(200, payload)
                return
            if cmd["kind"] == "reject":
                pid = cmd["pending_id"]
                removed = EXECUTOR.pending.pop(pid, None)
                if removed is None:
                    self._send_json(404, {"error": f"Unknown pending id {pid}"})
                    return
                self._send_json(200, _ack("Write rejected. The register was not changed.", extra={"status": "REJECTED", "pending_id": pid}))
                return
            if cmd["kind"] == "policy":
                SESSION.policy = cmd["policy"]
                SESSION.save()
                msg = (
                    "This chat is reads-only. I will still preview writes but I will not save them."
                    if SESSION.policy == "reads_only"
                    else "This chat allows writes again. INSERT/UPDATE/DELETE wait for your approval."
                )
                self._send_json(200, _ack(msg))
                return
            elif cmd["kind"] == "dare":
                SESSION.dare_left = int(cmd["dare_left"])
                SESSION.dare_defect = cmd["dare_defect"]
                SESSION.save()
                self._send_json(
                    200,
                    _ack(
                        f"Dare on: the next {SESSION.dare_left} turns inject `{SESSION.dare_defect}` unless you pick a Drift in the dropdown."
                    ),
                )
                return
            elif cmd["kind"] == "info":
                self._send_json(200, _ack(cmd["answer"]))
                return

            if cmd["kind"] != "execute":
                resolved, rewritten, rewrite_reason = SESSION.resolve(prompt)
            else:
                resolved = cmd["prompt"]
                rewritten = bool(cmd.get("rewritten"))
                rewrite_reason = cmd.get("rewrite_reason") or "explicit"
                if cmd.get("assurance") is False:
                    assurance_enabled = False

            if (defect in {None, "", "none"}) and SESSION.dare_left > 0:
                defect = SESSION.dare_defect
                SESSION.dare_left = max(0, SESSION.dare_left - 1)
                SESSION.save()

            self._send_json(
                200,
                _engine_turn(
                    user=prompt,
                    resolved=resolved,
                    rewritten=rewritten,
                    rewrite_reason=rewrite_reason,
                    pref=pref,
                    defect=defect,
                    assurance_enabled=bool(assurance_enabled),
                ),
            )
            return

        if path == "/api/ingest":
            from core.ingest import (
                IMAGE_TYPES,
                PDF_TYPES,
                decode_upload,
                extract_image_text,
                extract_pdf_text,
                ingest_meta,
                plan_queue,
            )

            filename = str(body.get("filename") or "upload")
            mime = str(body.get("mime") or "").lower()
            hint = str(body.get("prompt") or "").strip()
            pref = body.get("model_preference", "auto")
            defect = body.get("defect_injection", "none")
            assurance_enabled = body.get("assurance_enabled", True)
            if isinstance(assurance_enabled, str):
                assurance_enabled = assurance_enabled.strip().lower() not in {"0", "false", "off", "no"}
            try:
                data = decode_upload(body.get("content_b64") or "")
                if mime in PDF_TYPES or filename.lower().endswith(".pdf"):
                    extracted = extract_pdf_text(data)
                    source = "pdf_local"
                elif mime in IMAGE_TYPES or any(filename.lower().endswith(ext) for ext in (".png", ".jpg", ".jpeg", ".webp", ".gif")):
                    try:
                        extracted, source = extract_image_text(data)
                    except Exception as ocr_exc:
                        if hint:
                            extracted, source = hint, "user_hint_after_ocr_fail"
                        else:
                            raise ocr_exc
                else:
                    self._send_json(400, {"error": "Upload a PDF or an image (png/jpg/webp)."})
                    return
                planned_jobs = plan_queue(extracted, hint)
            except Exception as exc:
                self._send_json(200, {"status": "ERROR", "error": str(exc), "answer": f"Could not read file: {exc}", "pending_verify": False, "write_preview": None})
                return
            steps: list[dict] = []
            answers: list[str] = []
            last: dict = {}
            pending_id = None
            pending_verify = False
            n = len(planned_jobs)
            for i, job in enumerate(planned_jobs, 1):
                resolved, rewritten, why = SESSION.resolve(job["prompt"])
                last = _engine_turn(
                    user=f"[ingest {i}/{n} · {job.get('origin')}] {job['prompt']}",
                    resolved=resolved,
                    rewritten=rewritten or True,
                    rewrite_reason=why if rewritten else (job.get("why") or "ingest_split_task"),
                    pref=pref,
                    defect="none" if i > 1 else (defect if defect else "none"),
                    assurance_enabled=bool(assurance_enabled),
                )
                used = last.get("model_used") or "unknown"
                local = bool(last.get("is_local"))
                path_bits = [source, job.get("origin") or "file", used, "local" if local else "cloud"]
                steps.append(
                    {
                        "index": i,
                        "n": n,
                        "origin": job.get("origin"),
                        "planned_prompt": resolved,
                        "intent": last.get("intent"),
                        "model_used": used,
                        "is_local": local,
                        "assurance_action": last.get("assurance_action"),
                        "path": path_bits,
                        "tool": used,
                    }
                )
                answers.append(
                    f"=== Task {i}/{n} ===\n"
                    f"path: {' → '.join(str(x) for x in path_bits)}\n"
                    f"tool: {used} ({'local' if local else 'cloud'})\n"
                    f"intent: {last.get('intent')}\n\n"
                    f"{last.get('answer') or last.get('error') or ''}"
                )
                if last.get("pending_verify"):
                    pending_verify = True
                    pending_id = last.get("pending_id")
            last["answer"] = "\n\n".join(answers)
            last["pending_verify"] = pending_verify
            last["pending_id"] = pending_id
            last["ingest"] = ingest_meta(
                filename=filename,
                mime=mime,
                source=source,
                extracted=extracted,
                planned=" | ".join(j["prompt"] for j in planned_jobs),
                why="ingest_batch",
            )
            last["batch"] = {"n": n, "steps": steps}
            last["session"] = SESSION.snapshot()
            self._send_json(200, last)
            return

        if path == "/api/approve":
            if SESSION.policy == "reads_only":
                self._send_json(200, _ack("Reads-only chat — I did not save the register."))
                return
            pid = body.get("pending_id")
            if not pid:
                self._send_json(400, {"error": "pending_id is required"})
                return
            try:
                result = EXECUTOR.approve(pid)
            except KeyError as exc:
                self._send_json(404, {"error": str(exc)})
                return
            payload = _result_payload(result, EXECUTOR.get_telemetry(), extra={"human_approved": True})
            SESSION.record_approve(pending_id=pid, payload=payload, result=result)
            payload["session"] = SESSION.snapshot()
            self._send_json(200, payload)
            return

        if path == "/api/session/reset":
            self._send_json(200, SESSION.reset())
            return

        if path == "/api/reject":
            pid = body.get("pending_id")
            if not pid:
                self._send_json(400, {"error": "pending_id is required"})
                return
            removed = EXECUTOR.pending.pop(pid, None)
            if removed is None:
                self._send_json(404, {"error": f"Unknown pending id {pid}"})
                return
            self._send_json(200, {"status": "REJECTED", "pending_id": pid, "prompt": removed.get("prompt")})
            return

        self._send(404, "Not found", "text/plain; charset=utf-8")

    def _send(self, code: int, body: str, content_type: str = "text/plain; charset=utf-8") -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.end_headers()
        self.wfile.write(body.encode("utf-8"))

    def _send_json(self, code: int, data: dict) -> None:
        self._send(code, json.dumps(data, ensure_ascii=False), "application/json; charset=utf-8")


def main() -> None:
    host, port = "127.0.0.1", 8501
    from core.config import SETTINGS

    class ThreadedServer(ThreadingMixIn, HTTPServer):
        daemon_threads = True
        allow_reuse_address = True

    print("=" * 60, flush=True)
    print("  Adaptive Assurance Platform", flush=True)
    print(f"  Open: http://{host}:{port}", flush=True)
    print("=" * 60, flush=True)
    print(f"  Local model : {EXECUTOR.llm.resolve_local_model()}", flush=True)
    print(f"  Cloud model : {SETTINGS.openai_model}", flush=True)
    print(f"  Ollama      : {'OK' if EXECUTOR.llm.ollama_available() else 'NOT RUNNING'}", flush=True)
    print(f"  OpenAI      : {'configured' if SETTINGS.openai_api_key else 'MISSING'}", flush=True)
    print(f"  Groq        : {'configured' if SETTINGS.groq_api_key else 'MISSING'}", flush=True)
    print(f"  Estimator   : {EXECUTOR.guard.estimator.source}", flush=True)
    print("=" * 60, flush=True)
    ThreadedServer((host, port), Handler).serve_forever()


if __name__ == "__main__":
    main()
