import unittest
from fastapi.testclient import TestClient

from app.config import AppSettings
from app.diff_parser import (
    build_surrounding_context,
    extract_code_snippet,
    find_nearest_valid_line,
    parse_patch,
)
from app.github_client import _is_ci_noise_comment, evaluate_reviews
from app.llm_reviewer import _build_user_prompt, _extract_json_payload, _strip_ai_artifacts
from app.main import app
from app.models import DiffFile, ExistingComment, GenerateReviewRequest, PRDetail


class CoreReviewWorkbenchTests(unittest.TestCase):
    def test_diff_parser_and_snapping(self) -> None:
        patch = "@@ -10,4 +10,5 @@\n line10\n-old11\n+new11\n+new12\n line13"
        lines, r_lines, l_lines = parse_patch(patch)
        self.assertEqual(r_lines, [10, 11, 12, 13])
        self.assertEqual(l_lines, [10, 11, 12])

        df = DiffFile(
            filename="vllm_ascend/worker.py",
            patch=patch,
            lines=lines,
            valid_right_lines=r_lines,
            valid_left_lines=l_lines,
        )
        self.assertEqual(find_nearest_valid_line(df, 12, "RIGHT"), (12, False))
        self.assertEqual(find_nearest_valid_line(df, 14, "RIGHT"), (13, True))
        self.assertEqual(find_nearest_valid_line(df, 99, "RIGHT"), (None, False))
        self.assertIn("new12", extract_code_snippet(df, 12, "RIGHT"))

    def test_evaluate_reviews_approval_states(self) -> None:
        # Subsequent COMMENTED does not revoke APPROVED
        r1 = evaluate_reviews(
            [
                {"user": {"login": "alice"}, "state": "APPROVED", "commit_id": "aaa"},
                {"user": {"login": "alice"}, "state": "COMMENTED", "commit_id": "aaa"},
            ],
            current_user="bob",
            head_sha="bbb",
        )
        self.assertTrue(r1["is_approved"])
        self.assertEqual(r1["approvers"], ["alice"])
        self.assertFalse(r1["reviewed_by_me"])

        # DISMISSED revokes APPROVED; detects new commits since my review
        r2 = evaluate_reviews(
            [
                {"user": {"login": "alice"}, "state": "APPROVED", "commit_id": "aaa"},
                {"user": {"login": "alice"}, "state": "DISMISSED", "commit_id": "aaa"},
                {"user": {"login": "bob"}, "state": "COMMENTED", "commit_id": "aaa"},
            ],
            current_user="bob",
            head_sha="bbb",
        )
        self.assertFalse(r2["is_approved"])
        self.assertTrue(r2["reviewed_by_me"])
        self.assertTrue(r2["has_new_commits_since_my_review"])

    def test_ai_cleaner_and_json_extraction(self) -> None:
        self.assertEqual(
            _strip_ai_artifacts("⚠️ [CRITICAL] Possible OOB here."),
            "Possible OOB here.",
        )
        raw = (
            '```json\n'
            '{"summary": "", "comments": [{"path": "a.py", "line": 11, "side": "RIGHT", "body": "nit: check None"}]}\n'
            '```'
        )
        parsed = _extract_json_payload(raw)
        self.assertEqual(len(parsed["comments"]), 1)

    def test_fastapi_routes_and_dry_run_submit(self) -> None:
        client = TestClient(app)
        self.assertEqual(client.get("/api/health").json(), {"status": "ok"})
        self.assertEqual(client.get("/").status_code, 200)

        settings_res = client.get("/api/settings").json()
        self.assertEqual(settings_res["settings"]["github_owner"], "vllm-project")
        self.assertEqual(settings_res["settings"]["github_repo"], "vllm-ascend")

        dry = client.post(
            "/api/prs/23833/submit",
            json={
                "commit_id": "abc1234",
                "summary": "",
                "comments": [
                    {
                        "path": "a.py",
                        "line": 11,
                        "side": "RIGHT",
                        "body": "Could x be None here?",
                    }
                ],
                "dry_run": True,
            },
        )
        self.assertEqual(dry.status_code, 200, dry.text)
        body = dry.json()
        self.assertEqual(body["event"], "COMMENT")
        self.assertEqual(body["payload_preview"]["event"], "COMMENT")
        self.assertEqual(body["submitted_comment_count"], 1)

    def test_surrounding_context_and_history_dedup_prompt(self) -> None:
        source_lines = [f"line_{i} = {i}" for i in range(1, 120)]
        source_lines[29] = "def schedule_prefetch(self, layer_idx):"
        source_text = "\n".join(source_lines)

        patch = "@@ -70,3 +70,4 @@\n line_70 = 70\n+prefetch_now()\n line_71 = 71"
        lines, r_lines, l_lines = parse_patch(patch)
        df = DiffFile(
            filename="vllm_ascend/kv_pool.py",
            patch=patch,
            lines=lines,
            valid_right_lines=r_lines,
            valid_left_lines=l_lines,
        )
        ctx = build_surrounding_context(df, source_text, context_radius=30)
        self.assertIn("def schedule_prefetch(self, layer_idx):", ctx)
        self.assertIn("READ-ONLY", ctx)

        self.assertTrue(_is_ci_noise_comment("someone", "/run"))
        self.assertTrue(
            _is_ci_noise_comment(
                "github-actions[bot]",
                "[Bot]: run command accepted. E2E has been queued on the latest commit",
            )
        )
        self.assertFalse(
            _is_ci_noise_comment("reviewer1", "Could layer_idx be negative here?")
        )

        pr = PRDetail(
            number=23833,
            title="Decouple prefetch",
            body="This PR decouples prefetch scheduling from save scheduling.",
            html_url="https://github.com/vllm-project/vllm-ascend/pull/23833",
            state="open",
            author="dev1",
            head_sha="abc1234",
            head_ref="feat",
            base_ref="main",
            existing_comments=[
                ExistingComment(
                    source="review_comment",
                    user="reviewer1",
                    path="vllm_ascend/kv_pool.py",
                    line=71,
                    body="Could prefetch_now race with save?",
                )
            ],
            files=[df],
        )
        prompt, truncated = _build_user_prompt(
            pr=pr,
            files_to_review=[df],
            req=GenerateReviewRequest(
                include_existing_comments=True,
                include_surrounding_context=True,
            ),
            settings=AppSettings(),
            file_sources={"vllm_ascend/kv_pool.py": source_text},
        )
        self.assertFalse(truncated)
        self.assertIn("This PR decouples prefetch scheduling", prompt)
        self.assertIn("Could prefetch_now race with save?", prompt)
        self.assertIn("def schedule_prefetch(self, layer_idx):", prompt)


if __name__ == "__main__":
    unittest.main()
