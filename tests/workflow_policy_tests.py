"""Safeguard the single-main upstream workflow, arbitration, watchdog, Docker, and verified releases."""
import unittest
import os
import subprocess
import tempfile
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class WorkflowPolicyTests(unittest.TestCase):
    def test_public_releases_are_verified_with_docker_before_release(self):
        published = (ROOT / ".github/workflows/publish-release.yml").read_text(encoding="utf-8")
        self.assertIn("workflow_dispatch:", published)
        self.assertNotIn("\n  push:", published)
        self.assertIn("actions: read", published)
        self.assertIn('--commit "$sha"', published)
        self.assertIn("--status success", published)
        self.assertIn("sickshift-ci.yml bootstrap-platforms.yml", published)
        self.assertIn("validate-and-push-docker", published)
        self.assertIn("needs: [prepare-release, validate-and-push-docker]", published)
        self.assertIn('gh release create "$VERSION"', published)
        self.assertIn('--target "$RELEASE_SHA"', published)
        self.assertIn("docker buildx imagetools create", published)

    def test_release_gate_is_idempotent_and_fail_closed(self):
        workflow = (ROOT / ".github/workflows/publish-release.yml").read_text(encoding="utf-8")
        gate = textwrap.dedent(workflow.split("        id: ver\n", 1)[1]
                               .split("        run: |\n", 1)[1]
                               .split("\n  validate-and-push-docker:", 1)[0])
        stubs = {
            "git": """#!/bin/bash
case "$1" in
  rev-parse) if [[ "$2" == --verify ]]; then echo "$PUBLISHED_SHA"; else echo old; fi ;;
  ls-remote) [[ "$COLLISION" == yes ]] && echo "old refs/tags/v1.3.15"; exit 0 ;;
  *) exit 99 ;;
esac
""",
            "gh": """#!/bin/bash
case "$1 $2" in
  "api repos/pomercier/SickShift/git/ref/heads/main") echo "$MAIN_SHA" ;;
  "release list") echo "$PUBLISHED_TAG" ;;
  "release view") exit 1 ;;
  "run list")
    if [[ "$*" == *"--status success"* ]]; then
      if [[ "$*" == *"$MISSING_CHECK"* && -n "$MISSING_CHECK" ]]; then exit 0; fi
      echo 123
    else echo 0; fi ;;
  *) exit 99 ;;
esac
""",
            "python3": "#!/bin/bash\necho v1.3.15\n",
        }
        scenarios = [
            ("stale", {"MAIN_SHA": "new"}, 0, False, "Superseded"),
            ("already tagged", {"PUBLISHED_TAG": "v1.3.14", "PUBLISHED_SHA": "old"}, 0, False, "already published"),
            ("CI delayed", {"MISSING_CHECK": "bootstrap-platforms.yml"}, 0, False, "Waiting for successful"),
            ("ready", {}, 0, True, "Verified bootstrap-platforms.yml"),
            ("manual failed checks", {"AUTOMATIC": "false", "MISSING_CHECK": "bootstrap-platforms.yml"}, 1, False, "No successful"),
            ("tag collision", {"COLLISION": "yes"}, 1, False, "already exists"),
        ]
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for name, content in stubs.items():
                path = root / name
                path.write_text(content, encoding="utf-8")
                path.chmod(0o755)
            for label, overrides, code, ready, message in scenarios:
                with self.subTest(label=label):
                    output, summary = root / "output", root / "summary"
                    output.write_text("")
                    summary.write_text("")
                    env = dict(os.environ, PATH=f"{td}:{os.environ['PATH']}",
                               GITHUB_OUTPUT=str(output), GITHUB_STEP_SUMMARY=str(summary),
                               MAIN_SHA="old", PUBLISHED_TAG="", PUBLISHED_SHA="",
                               MISSING_CHECK="", COLLISION="", INPUT_VERSION="",
                               INPUT_BUMP="patch", AUTOMATIC="true")
                    env.update(overrides)
                    result = subprocess.run(["bash", "-c", gate], env=env, capture_output=True, text=True)
                    self.assertEqual(code, result.returncode, result.stdout + result.stderr)
                    self.assertEqual(ready, "ready=true" in output.read_text())
                    self.assertIn(message, result.stdout)
        self.assertIn("if: needs.prepare-release.outputs.ready == 'true'", workflow)

    def test_upstream_has_protected_three_stage_sync(self):
        upstream = (ROOT / ".github/workflows/upstream-watch.yml").read_text(encoding="utf-8")
        self.assertIn("cron: '*/15 * * * *'", upstream)
        self.assertIn("persist-credentials: false", upstream)
        self.assertIn("secrets.SICKSHIFT_SYNC_TOKEN", upstream)
        self.assertIn("needs.detect.outputs.needs_sync == 'true'", upstream)
        self.assertIn("needs.prepare.outputs.ready == 'true'", upstream)
        self.assertIn("scripts/auto_sync_sickgear.py detect", upstream)
        self.assertIn("scripts/auto_sync_sickgear.py prepare", upstream)
        self.assertIn("scripts/auto_sync_sickgear.py publish", upstream)

    def test_arbitration_and_watchdog_workflows_exist_and_are_protected(self):
        arb = (ROOT / ".github/workflows/arbitration-handler.yml").read_text(encoding="utf-8")
        self.assertIn("issue_comment:", arb)
        self.assertIn("persist-credentials: false", arb)
        self.assertIn("scripts/auto_sync_sickgear.py handle-comment", arb)
        self.assertIn("scripts/auto_sync_sickgear.py prepare-arbitration", arb)
        self.assertIn("scripts/auto_sync_sickgear.py publish", arb)

        wd = (ROOT / ".github/workflows/sync-watchdog.yml").read_text(encoding="utf-8")
        self.assertIn("cron: '17 */2 * * *'", wd)
        self.assertIn("scripts/watchdog.py", wd)

    def test_docker_workflow_validates_container_before_promoting_latest(self):
        docker_wf = (ROOT / ".github/workflows/docker-publish.yml").read_text(encoding="utf-8")
        self.assertIn("ghcr.io/pomercier/sickshift", docker_wf)
        self.assertIn("linux/amd64,linux/arm64", docker_wf)
        self.assertIn("needs: validate", docker_wf)
        self.assertIn("/dashboard/health", docker_wf)
        self.assertIn("sickbeard.db", docker_wf)
        self.assertIn("docker pull", docker_wf)

    def test_upstream_documentation_is_current(self):
        text = (ROOT / "docs/UPSTREAM.md").read_text(encoding="utf-8")
        self.assertIn("15 minutes", text)
        self.assertIn("single-branch", text)
        self.assertIn("GitHub's own Actions failure emails", text)
        self.assertIn("/approve", text)
        self.assertIn("sync-watchdog.yml", text)

    def test_rerun_macos_targets_sickshift_bootstrap_workflow(self):
        rerun = (ROOT / ".github/workflows/rerun-macos.yml").read_text(encoding="utf-8")
        self.assertIn("Cross-platform Python bootstrap", rerun)
        self.assertNotIn("Python Unit Tests", rerun)
        self.assertIn("gh run rerun", rerun)


if __name__ == "__main__":
    unittest.main()
